# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Headless ComfyUI runtime adapter — the image/video counterpart to
#          engine.py's llama-server. ComfyUI runs a node GRAPH, not an OpenAI
#          chat completion, so it CANNOT go through engine.py; this is a sibling
#          runner. It talks to ComfyUI ONLY over its HTTP API (POST /prompt,
#          GET /history, GET /view) as a SEPARATE PROCESS: ComfyUI is GPL-3.0, so
#          arm's-length HTTP is the boundary that keeps okuro (a sold product)
#          proprietary. okuro NEVER imports, forks, vendors, or ships ComfyUI —
#          it discovers an installed one, or launches the user's installed copy
#          under a broker VRAM lease. Entry is gated on the edition (air = off)
#          and the model's commercial licence (licensing.py, 3-state).
# index:
#   errors: ComfyError / ComfyNotInstalled / ComfyUnavailable / ComfyGenerationError
#           / ComfyNoGpuRoom (a runtime door could not book the job)
#           / ComfyStartFailed (its runtime's START failed / backs off: not a GPU wait)
#           / ComfyNoGraph (a model with no stored graph — okuro ships none, P5)
#           / ComfyCapExceeded (step 3b: an OOM past its booking — once a GPU wait)
#   def job_shape / job_headers (a load declares its job + shape + GB to a runtime door)
#   def door_hold            (how long a runtime door may hold a load: the POST waits for it)
#   def _door_refusal        (a door's 503 on ANY call, by its ONE reason (wait_reason):
#                             a wait -> ComfyNoGpuRoom, a failed start -> ComfyStartFailed,
#                             any other refusal -> ComfyDoorRefused)
#   def work_headers / mint_work (X-Okuro-Work / X-Okuro-Prompt; a work id for every run)
#   ComfyAdapter._own_submit / _await_owned / _adoptable / _collect_adopted (R12: every
#                            prompt under its durable row, inference/prompt_owner; a failed
#                            poll is retried in place; a takeover adopts, never resends)
#   ComfyAdapter._await_door (a run waits for its door's runtime BEFORE its short calls)
#   pick_runtime start_need  (a cold start must fit the runtime's own start booking)
#   pick_runtime claimed / runs_claimed / release_claim (a run picked but not yet in its
#                            runtime's ComfyUI queue counts there, in EVERY okuro process:
#                            claims are ledger rows, runtime_claims — slotline step 2a)
#   def _files_need          (model files -> GB to plan, x 1.2; run plans when no GB is given)
#   ComfyEndpoint / ComfyResult                (dataclasses)
#   class ComfyAdapter
#     resolve_endpoint (discover→launch) / generate / shutdown / stop_all
#     upload_input / run_graph  (a prebuilt graph → every saved file: music, 3D, …;
#                                no GB given -> _graph_need from its model files)
#   def run_home              (THE ComfyUI home a run uses: the pinned revision's, b5)
#   def _executed_meta        (submitted graph -> meta.executed + graph_sha256, R3)
#   def isolated_outputs      (isolated work: filename_prefix into the isolated subfolder)
#   def load_facts            (ComfyUI's own history -> did this run load weights
#                              (cold) / was every node served from its cache)
# AGENT_HEADER_END -->
"""Headless ComfyUI adapter — generate images (video later) over ComfyUI's HTTP API.

Flow of :meth:`ComfyAdapter.generate`:

    edition gate → licence gate → fill the stored graph (a Recipe's or a
    registered workflow's; okuro ships no built-in one) → resolve an
    endpoint (reuse a live ComfyUI, else launch okuro's own under a BURST lease)
    → POST /prompt → poll GET /history/{id} → GET /view the output bytes.

GPL boundary (load-bearing, do not "optimise" away): every interaction is HTTP
to a separate process. There is no ``import comfy`` anywhere in okuro, and okuro
does not distribute ComfyUI — the launch path locates an *already-installed*
ComfyUI (``main.py`` + its own venv) and shells out to it. No install found →
:class:`ComfyNotInstalled` with guidance, never an auto-download.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import subprocess
import sys
import contextlib
import contextvars
import itertools
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from okuro.inference.broker import BURST, Broker, Lease
from okuro.inference import comfy_registry
from okuro.db.engine import okuro_home

logger = logging.getLogger("okuro.inference.comfy")

_DEFAULT_HOST = "127.0.0.1"
# okuro targets its OWN coupled ComfyUI (provisioned by comfy_install) — it does
# NOT scan for and reuse foreign ComfyUI instances. OKURO_COMFYUI_ENDPOINTS is an
# EXPLICIT operator hook (comma-separated) for pointing okuro at a specific
# instance it manages/trusts; there is deliberately NO default port scan.
_OWN_MODEL_ID = "comfyui"     # engine-registry key for okuro's own instance
_HEALTH_TIMEOUT_S = 120.0     # cold ComfyUI start (torch import + node scan)
# Readiness poll — one HTTP GET, so cheap enough to ask often. Was 2.0: every
# ComfyUI start then waited up to 2 s past its real ready moment (the engine
# runner's same 2 s step was measured on 28 cold starts, 2026-11-05).
_HEALTH_POLL_S = 0.25
_HEARTBEAT_INTERVAL_S = 60.0
#: FLOOR of a run's EXECUTION budget (counted from the moment ComfyUI starts
#: executing the prompt, never from submit). The budget itself is derived from
#: the submitted graph's work — :func:`execution_budget`.
_GEN_TIMEOUT_S = 300.0
#: How long a submitted prompt may WAIT in ComfyUI's queue before it starts,
#: ON TOP of the execution budgets of the runs queued ahead of it (their
#: :data:`BUDGET_KEY`, else their graph's own budget). Separate from the
#: execution budget, so queue wait never eats it; on expiry the prompt is
#: deleted from the queue (it never touched the GPU). Measured 2026-11-05: a
#: fixed 1800 s removed MOVA clips queued behind one clip of 21–49 min.
_QUEUE_TIMEOUT_S = 1800.0
#: extra_data key of a submitted prompt: its execution budget in seconds.
BUDGET_KEY = "okuro_budget_s"
#: The words of an execution-budget overrun (:meth:`ComfyAdapter._await_entry`):
#: the run STARTED, so it is never a GPU wait (jobs.kinds._GPU_WAIT_LOG).
OVER_BUDGET = "over its execution budget"
#: Seconds per work unit (sampled step x CFG passes x frames x megapixels).
#: MEASURED 2026-10-04 (job 29d0390d965a): Wan 2.2 I2V A14B Quick, 4 steps,
#: CFG 1 (one pass), 49 frames, 640x640 = 80.3 units in ~58.5 s warm per clip
#: = 0.73 s/unit, model swap + VAE decode included. Rounded up.
_SEC_PER_UNIT = 0.75
#: Model load allowance on top of the sampled work (UNPROVEN: a cold load of
#: two 14B experts was never timed apart; generous on purpose).
_LOAD_ALLOWANCE_S = 180.0
#: Safety factor on the estimate (or on a measured duration).
_BUDGET_FACTOR = 2.0
_POLL_INTERVAL_S = 1.0
_TERMINATE_GRACE_S = 10.0
# Saved-file extensions that mark a video container (vs a still image). A video
# workflow's SaveWEBM/SaveVideo file is fetched into ComfyResult.videos, never
# ComfyResult.images.
_VIDEO_EXTS = (".webm", ".mp4", ".mkv", ".mov")
# Conservative default lease size when the caller doesn't estimate one. Real
# callers pass vram_gb from the bundle/fitting; this only avoids a zero-lease.
_DEFAULT_CKPT_VRAM_GB = 10.0


def run_home(runtime_pin: Optional[dict] = None, home: Optional[Path] = None) -> Path:
    """THE ComfyUI home a run uses (b5): the home of the revision its Recipe
    pins (``runtime_pin.comfyui_revision`` — the run goes to THAT revision's
    door, :meth:`ComfyAdapter.resolve_endpoint`), else ``home`` (an
    adapter's own), else the configured install. Its model folders decide a
    component's dir, its ``models/`` gets the component links, and its model
    dirs are where a run's VRAM need is read. An unknown / retired pin
    raises :class:`~okuro.inference.comfy_revisions.RevisionError`, as the
    endpoint choice does."""
    from okuro.inference import comfy_install

    if runtime_pin:
        from okuro.inference import comfy_revisions

        rev = comfy_revisions.home_for_pin(runtime_pin)
        if rev is not None:
            return Path(rev)
    return Path(home) if home is not None else comfy_install.comfy_home()


def _executed_meta(graph: dict, input_map: Optional[dict] = None) -> dict:
    """The run record's source of truth (okuro-produce R3): the values the
    SUBMITTED graph carries, walked once at the one seam every Comfy run
    passes. With the Recipe's ``input_map`` it also reads back EVERY slot
    (custom node inputs included — levers W1-runs). Never fails a run."""
    try:
        from okuro.inference.run_record import graph_sha256, walk_executed

        return {"executed": walk_executed(graph, input_map),
                "graph_sha256": graph_sha256(graph)}
    except Exception as exc:  # noqa: BLE001
        logger.warning("comfy: run record walk failed: %s", exc)
        return {}


def isolated_outputs(graph: dict) -> dict:
    """Isolated work: every node's ``filename_prefix`` points into the isolated
    subfolder of ComfyUI's output folder — in place, and returned."""
    from okuro.extensions.isolation import COMFY_SUBFOLDER

    for node in graph.values():
        ins = (node or {}).get("inputs") or {}
        if isinstance(ins.get("filename_prefix"), str):
            base = ins["filename_prefix"].replace("\\", "/").rsplit("/", 1)[-1] or "okuro"
            ins["filename_prefix"] = f"{COMFY_SUBFOLDER}/{base}"
    return graph


def load_facts(graph: dict, entry: Optional[dict]) -> dict:
    """What the runtime did for this run, read from ComfyUI's OWN record of it
    (its history entry's ``execution_cached`` message: the nodes it served
    from its cache instead of running them) — never okuro's guess.

    * ``cold`` — a model-file loader (a node whose input names a weights file,
      :data:`_MODEL_EXTS`) EXECUTED: this run loaded weights. False when every
      loader came from the runtime's cache.
    * ``loaded_nodes`` — those loader nodes.
    * ``served: "cache"`` — EVERY node came from the cache: no work was done,
      the result is the cache's (an identical earlier request).

    ``{}`` when the record carries no cache message or the graph names no
    model file: unknown, never a default."""
    cached = None
    for msg in (((entry or {}).get("status") or {}).get("messages") or []):
        if isinstance(msg, (list, tuple)) and len(msg) == 2 and msg[0] == "execution_cached":
            cached = {str(n) for n in ((msg[1] or {}).get("nodes") or [])}
    if cached is None:
        return {}
    nodes = {str(nid) for nid, node in (graph or {}).items() if isinstance(node, dict)}
    loaders = sorted(str(nid) for nid, node in (graph or {}).items()
                     if isinstance(node, dict)
                     and any(isinstance(v, str) and v.lower().endswith(_MODEL_EXTS)
                             for v in (node.get("inputs") or {}).values()))
    if nodes and nodes <= cached:
        return {"cold": False, "loaded_nodes": [], "served": "cache"}
    if not loaders:
        return {}
    loaded = [n for n in loaders if n not in cached]
    return {"cold": bool(loaded), "loaded_nodes": loaded}


def _num(v) -> Optional[float]:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _pairs(target) -> list:
    """A bound input-map target — ``[node, field]`` or a list of them — as
    a list of ``(node, field)`` pairs."""
    if isinstance(target, (list, tuple)) and target and isinstance(target[0], (list, tuple)):
        return [tuple(t) for t in target if isinstance(t, (list, tuple)) and len(t) == 2]
    if isinstance(target, (list, tuple)) and len(target) == 2:
        return [tuple(target)]
    return []


def _slot_work(graph: dict, input_map: Optional[dict]) -> dict:
    """The work a Recipe's ``input_map`` names, in the sampler walk's shape
    (``samplers`` + width / height / frames / batch_size): one sampler per
    node the ``steps`` slot is bound to — its steps, its own step range
    (``start_step`` / ``end_step`` by input name; a negative end = to the
    end) and its own ``cfg`` else the map's — so a sampler of ANY node class
    counts (kijai's WanVideoSampler, BasicScheduler, MovaGenerate …).
    Measured 2026-11-05: LongCat-Video Best (WanVideoSampler, 50 steps) had
    no graph estimate and got a budget from Quick runs — interrupted at step
    21/50 every time. ``{}`` when the map binds no literal steps."""
    if not input_map:
        return {}
    from okuro.inference.run_record import walk_executed

    slots = walk_executed(graph, input_map).get("slots") or {}

    def nums(v) -> list[float]:
        return [n for n in (_num(x) for x in (v if isinstance(v, list) else [v]))
                if n is not None]

    cfgs = [c for k in ("cfg", "cfg_high", "cfg_low") for c in nums(slots.get(k))]
    map_cfg = next((c for c in cfgs if abs(c - 1.0) > 1e-6), cfgs[0] if cfgs else None)
    samplers, seen = [], set()
    for node_id, field in _pairs(input_map.get("steps")):
        inp = ((graph or {}).get(node_id) or {}).get("inputs") or {}
        n = _num(inp.get(field))
        if n is None or node_id in seen:
            continue
        seen.add(node_id)
        smp: dict = {"steps": n}
        for key, names in (("start_at_step", ("start_at_step", "start_step")),
                           ("end_at_step", ("end_at_step", "end_step"))):
            v = next((_num(inp.get(k)) for k in names if _num(inp.get(k)) is not None), None)
            if v is not None and v >= 0:
                smp[key] = v
        cfg = _num(inp.get("cfg"))
        cfg = map_cfg if cfg is None else cfg
        if cfg is not None:
            smp["cfg"] = cfg
        samplers.append(smp)
    if not samplers:
        return {}
    out: dict = {"samplers": samplers}
    for k in ("width", "height", "batch_size"):
        if nums(slots.get(k)):
            out[k] = max(nums(slots.get(k)))
    frames = nums(slots.get("frames"))
    secs, fps = nums(slots.get("seconds")), nums(slots.get("fps"))
    if frames:
        out["frames"] = max(frames)
    elif secs and fps:
        out["frames"] = max(secs) * max(fps)
    return out


def _units(ex: dict) -> Optional[float]:
    """Work units of a walk (:func:`work_units`); None when no sampler ran."""
    steps = 0.0
    for s in ex.get("samplers") or []:
        total = s.get("steps")
        if not isinstance(total, (int, float)) or total <= 0:
            continue
        start = s.get("start_at_step") if isinstance(s.get("start_at_step"), (int, float)) else 0
        end = s.get("end_at_step") if isinstance(s.get("end_at_step"), (int, float)) else total
        ran = max(0.0, min(float(end), float(total)) - max(0.0, float(start)))
        cfg = s.get("cfg")
        passes = 2.0 if isinstance(cfg, (int, float)) and abs(float(cfg) - 1.0) > 1e-6 else 1.0
        steps += ran * passes
    if steps <= 0:
        return None
    w, h = ex.get("width"), ex.get("height")
    mp = (float(w) * float(h) / 1e6) if isinstance(w, (int, float)) and \
        isinstance(h, (int, float)) and w > 0 and h > 0 else 1.0
    frames = ex.get("frames") if isinstance(ex.get("frames"), (int, float)) else 1
    batch = ex.get("batch_size") if isinstance(ex.get("batch_size"), (int, float)) else 1
    return steps * mp * max(1.0, float(frames)) * max(1.0, float(batch))


def work_units(graph: dict, input_map: Optional[dict] = None) -> Optional[float]:
    """The submitted graph's sampling work: per sampler, the steps it actually
    runs x CFG passes (ComfyUI skips the negative pass at CFG 1 — comfy/
    samplers.py ``isclose(cond_scale, 1.0)``), summed, x frames x megapixels x
    batch. Read twice — the core samplers from the graph, and every sampler
    the Recipe's ``input_map`` binds (:func:`_slot_work`) — and the larger
    counts, so a graph with a core image pass beside a wrapper video sampler
    is never budgeted for the image alone. None when neither names literal
    steps (a graph whose cost this cannot read — the floor then applies); a
    Recipe whose map binds ``steps`` and still reads as nothing is logged as
    a WARNING (a bug here falls back to the floor — the 2026-11-05 incident)."""
    from okuro.inference.run_record import walk_executed

    readings: list[float] = []
    try:
        core = _units(walk_executed(graph))
        if core:
            readings.append(core)
    except Exception as exc:  # noqa: BLE001 — never fails a run
        logger.debug("comfy: sampler walk unreadable: %s", exc)
    mapped = bool(input_map and _pairs(input_map.get("steps")))
    try:
        slot = _units(_slot_work(graph, input_map)) if input_map else None
        if slot:
            readings.append(slot)
        elif mapped:
            logger.warning("comfy: the Recipe binds steps but its work reads as nothing — "
                           "the run gets the floor budget")
    except Exception as exc:  # noqa: BLE001 — never fails a run
        (logger.warning if mapped else logger.debug)(
            "comfy: work estimate from the input map failed: %s", exc)
    return max(readings) if readings else None


def execution_budget(graph: dict, *, floor_s: float = _GEN_TIMEOUT_S,
                     expected_s: Optional[float] = None,
                     override_s: Optional[float] = None,
                     input_map: Optional[dict] = None) -> dict:
    """Seconds a run may EXECUTE (from ComfyUI's execution start), and why.

    ``override_s`` (a caller's explicit ``timeout_s``) wins as given. Else::

        budget = max(floor, LOAD + K x max(estimate, expected))
        estimate = SEC_PER_UNIT x work_units(graph, input_map)

    ``expected_s`` is a MEASURED duration of the same run shape (Make's past
    runs of this engine at this quality), when the store has one;
    ``input_map`` (the Recipe's) lets the estimate read any sampler's work.
    Returns ``{"seconds", "basis", "estimate_s", "expected_s"}``.
    """
    if override_s:
        return {"seconds": float(override_s), "basis": "caller timeout",
                "estimate_s": None, "expected_s": expected_s}
    units = work_units(graph, input_map)
    est = round(units * _SEC_PER_UNIT, 1) if units else None
    exp = float(expected_s) if expected_s and expected_s > 0 else None
    work = max(est or 0.0, exp or 0.0)
    if not work:
        return {"seconds": float(floor_s), "basis": "floor (work unreadable)",
                "estimate_s": None, "expected_s": None}
    derived = _LOAD_ALLOWANCE_S + _BUDGET_FACTOR * work
    basis = ("measured" if exp is not None and exp >= (est or 0.0) else "graph estimate")
    if derived <= floor_s:
        basis = f"floor ({basis} {work:.0f}s)"
    return {"seconds": round(max(float(floor_s), derived), 1), "basis": basis,
            "estimate_s": est, "expected_s": exp}


class _QueueAhead:
    """The runs queued ahead of one prompt, as one wait has seen them
    (:meth:`ComfyAdapter._note_ahead`): ``budgets`` ``{prompt_id: seconds |
    None}`` (None = its length cannot be known) and whether such an unknown
    one is running right now. The queue bound (:meth:`ComfyAdapter.
    _await_entry`) is the base plus the KNOWN budgets — deliberately their
    ceilings, not their likely times: a wait must never remove a run that
    would have started — and its clock stands still while an unknown one
    runs: no number is invented for work okuro cannot read."""

    def __init__(self) -> None:
        self.budgets: dict = {}
        self.unknown_running = False

    def seconds(self) -> float:
        return sum(v for v in self.budgets.values() if v)

    def __len__(self) -> int:
        return len(self.budgets)


class ComfyError(RuntimeError):
    """Base for ComfyUI adapter failures."""


class ComfyNotInstalled(ComfyError):
    """No live ComfyUI to reuse and no installed ComfyUI to launch."""


class ComfyUnavailable(ComfyError):
    """local inference is off for this edition (air)."""


class ComfyLicenseBlocked(ComfyError):
    """The selected model's licence does not permit this org's commercial use."""

    def __init__(self, message: str, gate: dict):
        super().__init__(message)
        self.gate = gate


class ComfyGenerationError(ComfyError):
    """Submission failed, timed out, or produced no image."""


class ComfyNoGraph(ComfyGenerationError):
    """No stored graph for this model: okuro ships no built-in family graph
    (Onboarding v2 P5) — a model runs through its Recipe's graph or a
    registered workflow."""


class ComfyNoGpuRoom(ComfyGenerationError):
    """The runtime's door refused the job: its lease could not grow to the
    job's need (503 — waited and alerted by day, skipped at night, P5). The
    job never reached ComfyUI. ``explain`` = who holds the GPU.
    ``wait_reason`` (inference/wait_reason): a WAIT code — the door's own,
    else ``gpu_skipped`` / ``gpu_busy`` (handed back) / ``gpu_wait``."""

    def __init__(self, message: str, *, explain: Optional[dict] = None, skipped: bool = False,
                 wait_reason: Optional[str] = None):
        from okuro.inference import wait_reason as W

        super().__init__(message)
        self.explain = explain or {}
        self.skipped = bool(skipped)
        self.wait_reason = wait_reason if W.is_wait(wait_reason) else (
            W.GPU_SKIPPED if self.skipped else W.GPU_BUSY if self.explain.get("busy")
            else W.GPU_WAIT)


class ComfyDoorRefused(ComfyGenerationError):
    """The runtime's door refused the job for a reason that is NOT a wait
    (``wait_reason``: never_fits, runtime_down, owner_down, timeout — the
    door's own code). The job never reached ComfyUI; it fails with that
    reason instead of asking again for ever (p0 S4-02)."""

    def __init__(self, message: str, *, wait_reason: str, explain: Optional[dict] = None):
        super().__init__(message)
        self.wait_reason = wait_reason
        self.explain = explain or {}


class ComfyStartFailed(ComfyGenerationError):
    """The runtime's door could not START its runtime (it exited, never got
    healthy, a file it needs is missing) or is backing off after failed
    starts — NOT a GPU wait: asking again before ``retry_after_s`` is refused
    without a lease. ``cause`` is the start guard's class."""

    #: inference/wait_reason: a failed start is never a wait
    wait_reason = "start_failed"

    def __init__(self, message: str, *, cause: Optional[str] = None,
                 retry_after_s: Optional[float] = None, kind: str = "start_failed"):
        super().__init__(message)
        self.cause = cause
        self.retry_after_s = retry_after_s
        self.kind = kind


#: A door's 503 ``kind`` for a failed start (runtimes.RuntimeStartFailed).
START_FAILURE_KINDS = ("start_failed", "backing_off")


class ComfyCancelled(ComfyError):
    """The caller cancelled the generation mid-flight (ComfyUI /interrupt)."""


class ComfyCapExceeded(ComfyGenerationError):
    """Slotline step 3b (R10): the runtime ended the prompt on an allocation
    PyTorch refused past a per-process cap — the GPU owner's cap at the
    job's booking (comfy_cap.is_cap_oom, read from ComfyUI's own error): the
    run grew past its booking and failed ITSELF. Its prompt outcome is ``cap_exceeded``: the job's next
    admission books the card's reach (Broker._cap_retry). The FIRST one of a
    durable Make job is a GPU wait (``wait_reason`` ``gpu_wait``: Make
    re-queues it); a minted-work caller's, or a job's second, fails."""

    def __init__(self, message: str, *, status: Optional[dict] = None):
        super().__init__(message)
        self.status = status or {}
        self.wait_reason: Optional[str] = None


class ComfyWithdrawn(ComfyCancelled):
    """The caller withdrew a run that had NOT reached its runtime yet
    (``should_withdraw``: Make's Pause while the shot waited for its GPU
    turn). Nothing was queued on ComfyUI — a POST cut in the instant the door
    relayed it is taken off again by its own id (inference/prompt_owner) —
    and the door gave its GPU-queue place back. Not a failure, not the end
    of the job: it waits in line again (``withdrawn``)."""

    withdrawn = True


class _Halt:
    """ONE stop predicate for a wait before the prompt is queued: a cancel or
    a withdraw. It remembers which one fired (``by``) — what a cut wait was
    is decided then, never by reading the flags again later (a Resume right
    after a Pause must not turn the withdraw into a failure); a cancel always
    wins."""

    def __init__(self, should_cancel: Optional[Callable[[], bool]],
                 should_withdraw: Optional[Callable[[], bool]]):
        self.cancel, self.withdraw = should_cancel, should_withdraw
        self.by: Optional[str] = None

    def __call__(self) -> bool:
        if self.cancel is not None and self.cancel():
            self.by = "cancel"
            return True
        if self.withdraw is not None and self.withdraw():
            self.by = self.by or "withdraw"
            return True
        return False


def _halt_of(should_cancel: Optional[Callable[[], bool]],
             should_withdraw: Optional[Callable[[], bool]]) -> Optional[_Halt]:
    """:class:`_Halt` — None when the caller gave neither."""
    if should_cancel is None and should_withdraw is None:
        return None
    return _Halt(should_cancel, should_withdraw)


def _as_withdrawn(exc: BaseException, halt: Optional[_Halt]) -> BaseException:
    """A cut wait (:class:`ComfyCancelled`) that the WITHDRAW asked for — not
    a cancel — as :class:`ComfyWithdrawn`, keeping whether the prompt may
    have been sent; any other exception unchanged."""
    if halt is None or halt.by != "withdraw" or not isinstance(exc, ComfyCancelled) \
            or isinstance(exc, ComfyWithdrawn):
        return exc
    if halt.cancel is not None and halt.cancel():
        return exc                        # cancelled meanwhile: a cancel wins
    out = ComfyWithdrawn(f"withdrawn before it started: {exc}")
    out.prompt_maybe_sent = getattr(exc, "prompt_maybe_sent", None)
    out.__cause__ = exc
    return out


def _settled(exc: BaseException, outcome: str, *, timeout: bool = False) -> BaseException:
    """``exc`` says what became of its prompt (``prompt_outcome``: the
    poll already took it off — ``stopped`` — or the runtime ended it —
    ``failed``) and, for a run that ran out of its own time, its reason
    (``wait_reason`` ``timeout``: never a GPU wait)."""
    exc.prompt_outcome = outcome
    if timeout:
        exc.wait_reason = "timeout"
    return exc


@dataclass
class ComfyEndpoint:
    """A resolved ComfyUI endpoint and, if okuro launched it, its lifecycle."""

    endpoint: str
    launched: bool = False
    pid: int = 0
    lease: Optional[Lease] = None
    process: object = None
    log_path: Optional[Path] = None
    #: the runtime (gpu.runtimes name) whose door this endpoint is — it holds
    #: its own lease; a run through it books nothing here
    runtime: Optional[str] = None
    _stop: threading.Event = field(default_factory=threading.Event, repr=False)
    _hb: Optional[threading.Thread] = field(default=None, repr=False)
    #: the pick's claim on ``runtime`` until the run's prompt is queued
    #: (:func:`release_claim`)
    _claim: Optional[tuple] = field(default=None, repr=False, compare=False)


@dataclass
class ComfyResult:
    prompt_id: str
    images: list[bytes]
    endpoint: str
    meta: dict = field(default_factory=dict)
    #: Video-container bytes (webm/mp4/gif) a video workflow saved. Empty for an
    #: image generation; ``images`` is empty for a video one.
    videos: list[bytes] = field(default_factory=list)
    #: Every saved OUTPUT file of a :meth:`ComfyAdapter.run_graph` run, whatever
    #: its kind: ``{"filename", "key", "data"}`` (``key`` = the history key the
    #: save node reported it under: images / audio / 3d / videos / …).
    files: list[dict] = field(default_factory=list)


def _door_refusal(exc: "urllib.error.HTTPError"):
    """A runtime door's 503 (okuro JSON, P5: it could not book the job or start
    its runtime) as an exception that carries the door's ONE reason
    (inference/wait_reason), whatever the call — the submit, or a GET before
    it (object_info, uploads) or after it: a wait = :class:`ComfyNoGpuRoom`,
    a failed start = :class:`ComfyStartFailed`, any other refusal =
    :class:`ComfyDoorRefused`. None for any other HTTP error. Measured
    2026-11-04: the door's 503 on a pre-submit GET reached Make as a bare
    "HTTP Error 503: " and failed the job for good."""
    if exc.code != 503:
        return None
    try:
        body = json.loads(exc.read().decode() or "{}")
    except (ValueError, OSError):
        body = {}
    if not isinstance(body, dict) or body.get("door") != "okuro":
        return None
    from okuro.inference import wait_reason as W

    # ONE machine-readable reason (the door's ``reason``; a door from before
    # step 2b: read from its ``kind``) — never the error's words
    reason = W.door_reason(body)
    if reason == W.START_FAILED:
        retry = body.get("retry_after_s")
        if retry is None:
            try:
                retry = float(exc.headers.get("Retry-After")) if exc.headers else None
            except (TypeError, ValueError):
                retry = None
        kind = body.get("kind") if body.get("kind") in START_FAILURE_KINDS else "start_failed"
        return ComfyStartFailed(str(body.get("error") or "its runtime did not start"),
                                cause=body.get("cause"), retry_after_s=retry, kind=str(kind))
    if not W.is_wait(reason):
        return ComfyDoorRefused(str(body.get("error") or f"its runtime refused the job ({reason})"),
                                wait_reason=reason, explain=body.get("explain"))
    return ComfyNoGpuRoom(str(body.get("error") or "no GPU room for this job"),
                          explain=body.get("explain"), skipped=bool(body.get("skipped")),
                          wait_reason=reason)


def _default_get(url: str, timeout: float = 10.0) -> dict:
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        door = _door_refusal(exc)
        if door is None:
            raise
        raise door from exc


def _default_get_bytes(url: str) -> bytes:
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.read()
    except urllib.error.HTTPError as exc:
        door = _door_refusal(exc)
        if door is None:
            raise
        raise door from exc


def _default_post(url: str, payload: dict, headers: Optional[dict] = None,
                  timeout: float = 30.0) -> dict:
    data = json.dumps(payload).encode()
    req = urllib.request.Request(
        url, data=data, method="POST",
        headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        # a runtime door that could not book the job (okuro JSON, P5)
        door = _door_refusal(exc)
        if door is None:
            raise
        raise door from exc


def _post_cancellable(url: str, payload: dict, headers: Optional[dict] = None,
                      timeout: float = 30.0,
                      should_cancel: Optional[Callable[[], bool]] = None) -> dict:
    """:func:`_default_post` that a cancel can cut (slotline step 2b, review
    LB-2): the /prompt POST a runtime door HOLDS while its booking grows (up
    to its door_hold, minutes). A cancel shuts the connection down
    (inference/http_exchange): the door sees its client gone, gives the
    load's GPU-queue place back and never relays it — :class:`ComfyCancelled`
    at once. Answers map as :func:`_default_post`'s do (a door 503 by its
    reason, any other HTTP error raised as urllib's HTTPError)."""
    from okuro.inference.http_exchange import Cancelled, exchange

    try:
        status, ctype, body = exchange(
            "POST", url, headers={"Content-Type": "application/json", **(headers or {})},
            data=json.dumps(payload).encode(), timeout=float(timeout),
            should_cancel=should_cancel)
    except Cancelled as exc:
        err = ComfyCancelled("generation cancelled while its runtime's door held it")
        err.prompt_maybe_sent = exc.sent
        raise err from exc
    return _answer_of(url, status, ctype, body)


def _get_cancellable(url: str, timeout: float = 10.0,
                     should_cancel: Optional[Callable[[], bool]] = None) -> dict:
    """:func:`_default_get` that a cancel can cut: the first GET through a
    runtime door waits while the door STARTS its runtime (its lease in the GPU
    queue, up to its door_hold). A cut is a FIN the door reads at once: a
    start nobody else waits for is abandoned and its ticket given back —
    :class:`ComfyCancelled` at once. Answers map as :func:`_default_get`'s."""
    from okuro.inference.http_exchange import Cancelled, exchange

    try:
        status, ctype, body = exchange("GET", url, timeout=float(timeout),
                                       should_cancel=should_cancel)
    except Cancelled as exc:
        err = ComfyCancelled("cancelled while its runtime's door started the runtime")
        err.prompt_maybe_sent = False          # a read: no prompt goes with it
        raise err from exc
    return _answer_of(url, status, ctype, body)


def _answer_of(url: str, status: int, ctype: str, body: bytes) -> dict:
    """An exchange's answer as urllib's would be: JSON below 400, a door 503
    by its reason, any other HTTP error as urllib's HTTPError."""
    import email.message
    import io

    if status >= 400:
        hdrs = email.message.Message()
        hdrs["Content-Type"] = ctype or "application/octet-stream"
        http_err = urllib.error.HTTPError(url, status, "", hdrs, io.BytesIO(body))
        door = _door_refusal(http_err)
        if door is None:
            raise urllib.error.HTTPError(url, status, "", hdrs, io.BytesIO(body))
        raise door from http_err
    return json.loads(body.decode() or "{}")


def _takes_headers(fn, name: str = "headers") -> bool:
    """Does an injected ``http_post`` accept ``name=`` (``headers``: the job
    declaration; ``timeout``: how long a door may hold the load)?"""
    import inspect

    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(p.name == name or p.kind is p.VAR_KEYWORD for p in params)


def runtime_upstream(runtime: Optional[str]) -> Optional[str]:
    """The runtime ``runtime``'s OWN port (its spec's ``upstream``), or None
    (no runtime door, or an unreadable spec). Stops and the takeover's reads
    go there, never through the door (step 2b, review L-0)."""
    if not runtime:
        return None
    try:
        from okuro.inference.runtime_data import raw_spec

        raw = raw_spec(runtime)
        if raw is None:
            from okuro.inference import comfy_revisions

            raw = comfy_revisions.runtime_raw(runtime)
    except Exception:  # noqa: BLE001 — unreadable: the door is the only address
        logger.debug("upstream of %s: spec unreadable", runtime, exc_info=True)
        return None
    up = str((raw or {}).get("upstream") or "").rstrip("/")
    return up or None


def door_hold(runtime: Optional[str]) -> Optional[float]:
    """How long a load sent to the runtime ``runtime``'s door may be held
    there before it is relayed or refused (runtimes.door_hold_s): a pinned
    ComfyUI revision's own runtime, or a configured / registered runtime.
    None = no okuro door (the caller's plain timeout stands)."""
    if not runtime:
        return None
    from okuro.inference.runtimes import door_hold_s

    try:
        from okuro.inference.runtime_data import raw_spec

        raw = raw_spec(runtime)
        if raw is None:
            from okuro.inference import comfy_revisions

            raw = comfy_revisions.runtime_raw(runtime)
    except Exception:  # noqa: BLE001 — unreadable: the default bounds still beat 30 s
        logger.debug("door hold of %s: spec unreadable", runtime, exc_info=True)
        raw = None
    return door_hold_s(raw)


#: How long a run waits for a runtime door's start when its hold is unknown.
_DOOR_READY_S = 300.0

#: File endings of the model weights a ComfyUI loader names.
_MODEL_EXTS = (".safetensors", ".ckpt", ".pt", ".pth", ".bin", ".gguf", ".sft")


def _files_need(paths) -> float:
    """GB to plan for loading these model files: their size x 1.2 (weights +
    activations, the ability map's diffusion rule), each file counted once.
    Unreadable files count 0; none readable -> 0.0."""
    total, seen = 0, set()
    for p in paths:
        try:
            real = Path(p).resolve()
            if real in seen:
                continue
            total += real.stat().st_size
            seen.add(real)
        except OSError:
            continue
    return round(total / 1024 ** 3 * 1.2, 1) if total else 0.0


#: Graph inputs a ComfyUI job's peak depends on besides its models (p0 S4-06:
#: dasiwa-wan 11.3-38.3 GB under one key, longcat 0.6-30.0) — the job's SHAPE.
_SHAPE_WIDTH = ("width",)
_SHAPE_HEIGHT = ("height",)
_SHAPE_FRAMES = ("length", "frames", "num_frames", "video_frames", "frame_count",
                 "video_length")
_SHAPE_BATCH = ("batch_size",)
#: Nodes that start a job from a picture / a clip (i2v vs t2v, img2img vs t2i).
_SHAPE_SOURCES = {"LoadImage": "img", "LoadImageMask": "img", "LoadImageOutput": "img",
                  "LoadVideo": "vid", "VHS_LoadVideo": "vid"}


#: Integer primitive nodes whose ONE int literal a linked dimension may be read
#: from (core PrimitiveInt; KJNodes INTConstant). Any other node — a math or
#: fps node with a literal of its own — is never read (step 3a review C2).
_INT_PRIMITIVES = frozenset({"PrimitiveInt", "INTConstant"})


def _literal(graph: dict, v) -> Optional[int]:
    """A dimension's value: a literal int, or a link (``[node, slot]``)
    followed ONE hop to a known integer primitive (:data:`_INT_PRIMITIVES`)
    whose inputs hold exactly one int literal, its ``value`` — else None: the
    value is not readable from the graph (step 3a review C2)."""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return int(v)
    if isinstance(v, (list, tuple)) and v:
        src = (graph or {}).get(str(v[0]))
        if not isinstance(src, dict) or str(src.get("class_type") or "") not in _INT_PRIMITIVES:
            return None
        ins = src.get("inputs") or {}
        ints = [x for x in ins.values() if isinstance(x, int) and not isinstance(x, bool)]
        got = ins.get("value")
        if len(ints) == 1 and isinstance(got, int) and not isinstance(got, bool):
            return int(got)
    return None


def job_shape(graph: Optional[dict]) -> str:
    """The SHAPE of a ComfyUI job — ``<w>x<h>[x<frames>f][x<batch>b][+img|+vid]``:
    the largest width, height, frame count and batch any node of the graph
    asks for, and whether it starts from a picture or a clip. Its measured
    profile is keyed by it (R3: model x runtime x job shape); "" when the
    graph names none of them. A dimension fed by a link okuro cannot read
    (one hop to a literal ``value`` is followed) is ``?`` — such a shape is
    never compared with a measured one and never measured itself
    (profiles.shape_size / observe, review C2): a 241-frame clip whose
    length comes from a graph input is not "1 frame"."""
    w = h = frames = batch = 0
    unknown: set = set()
    src = ""
    for node in (graph or {}).values():
        if not isinstance(node, dict):
            continue
        src = _SHAPE_SOURCES.get(str(node.get("class_type") or ""), "") or src
        for k, raw in (node.get("inputs") or {}).items():
            k = str(k).lower()
            if k not in _SHAPE_WIDTH + _SHAPE_HEIGHT + _SHAPE_FRAMES + _SHAPE_BATCH:
                continue
            v = _literal(graph, raw)
            if v is None:
                if isinstance(raw, (list, tuple)):          # a link okuro cannot read
                    unknown.add("w" if k in _SHAPE_WIDTH else "h" if k in _SHAPE_HEIGHT
                                else "f" if k in _SHAPE_FRAMES else "b")
                continue                                   # text and other values
            if k in _SHAPE_WIDTH:
                w = max(w, v)
            elif k in _SHAPE_HEIGHT:
                h = max(h, v)
            elif k in _SHAPE_FRAMES:
                frames = max(frames, v)
            elif k in _SHAPE_BATCH:
                batch = max(batch, v)
    if not (w or h or frames > 1 or batch > 1 or unknown):
        return ""
    out = f"{'?' if 'w' in unknown else w}x{'?' if 'h' in unknown else h}"
    if "f" in unknown:
        out += "x?f"
    elif frames > 1:
        out += f"x{frames}f"
    if "b" in unknown:
        out += "x?b"
    elif batch > 1:
        out += f"x{batch}b"
    return out + (f"+{src}" if src else "")


def job_headers(job: Optional[str], need_gb: float = 0.0, *,
                graph: Optional[dict] = None) -> dict:
    """What a load tells a runtime door about itself: its job (engine or
    workflow) WITH its shape (:func:`job_shape` of ``graph``, ``<job>@<shape>``
    — the key its measured profile is learned and booked under) and the GB it
    declares (an estimate: the authority books the measured profile once one
    exists). The job's admission is decided before ComfyUI sees it."""
    if not job:
        return {}
    text = " ".join(str(job).split())
    shape = job_shape(graph) if graph else ""
    if shape:
        text = f"{text[:max(1, 119 - len(shape))]}@{shape}"
    out = {"X-Okuro-Job": text[:120]}
    if need_gb and float(need_gb) > 0:
        out["X-Okuro-Need-GB"] = f"{float(need_gb):.1f}"
    return out


#: the owner work and the prompt of a load, for the runtime door (step 2b)
WORK_HEADER = "X-Okuro-Work"
PROMPT_HEADER = "X-Okuro-Prompt"


def work_headers(work: Optional[str], prompt_id: Optional[str] = None) -> dict:
    """``X-Okuro-Work`` (the owner work id: a Make job's, or one minted for
    the call) and ``X-Okuro-Prompt`` (okuro's id of THIS prompt) — what the
    door and the admission authority key a prompt on."""
    out = {}
    if work:
        out[WORK_HEADER] = " ".join(str(work).split())[:120]
    if prompt_id:
        out[PROMPT_HEADER] = str(prompt_id)[:64]
    return out


def mint_work() -> str:
    """A work id for a run whose caller has none (Studio, MCP generate, a
    deck's image): its prompt is okuro work too (R13), owned by the call."""
    return "w-" + os.urandom(8).hex()


def _default_upload(url: str, filename: str, data: bytes) -> dict:
    """POST one file to ComfyUI's ``/upload/image`` (multipart) — how an input
    picture reaches a ``LoadImage`` node. Returns ComfyUI's JSON answer."""
    boundary = "okuro" + os.urandom(8).hex()
    parts = [
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"overwrite\"\r\n\r\ntrue\r\n",
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"type\"\r\n\r\ninput\r\n",
    ]
    head = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; "
            f"filename=\"{filename}\"\r\nContent-Type: application/octet-stream\r\n\r\n")
    body = "".join(parts).encode() + head.encode() + data + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(
        url, data=body, method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        # a runtime door's 503 on an upload carries its reason like any call
        door = _door_refusal(exc)
        if door is None:
            raise
        raise door from exc


def _default_spawn(argv: list[str], env: dict[str, str], cwd: Path, log_path: Path):
    log_path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(log_path, "ab", buffering=0)
    return subprocess.Popen(
        argv, cwd=str(cwd), env={**os.environ, **env},
        stdout=fh, stderr=subprocess.STDOUT, start_new_session=True)


def _free_port(host: str = _DEFAULT_HOST) -> int:
    # okuro's own ComfyUI binds inside the reserved local-inference band (133xx).
    from okuro.system.port_registry import pick_free_port
    return pick_free_port(host=host)


# ComfyUI node class_type → a human progress phrase (never node/graph jargon to
# the user). Used to label `executing` transitions; sampler `progress` messages
# drive the actual percentage.
_NODE_PHASE = {
    "CheckpointLoaderSimple": "Loading the model…",
    "UNETLoader": "Loading the model…",
    "DualCLIPLoader": "Loading the model…",
    "VAELoader": "Loading the model…",
    "CLIPTextEncode": "Understanding your prompt…",
    "KSampler": "Generating…",
    "VAEDecode": "Finishing the image…",
    "SaveImage": "Saving…",
    "CLIPLoader": "Loading the model…",
    "ImageOnlyCheckpointLoader": "Loading the model…",
    "CLIPVisionEncode": "Looking at the picture…",
    "VAEDecodeAudio": "Finishing the music…",
    "SaveAudioMP3": "Saving…",
    "VoxelToMesh": "Building the shape…",
    "SaveGLB": "Saving…",
}


#: Nodes whose progress messages are SAMPLING STEPS — one pass each. A graph
#: may run several (Wan 2.2: a high-noise pass, then a low-noise pass).
_SAMPLING_PASSES = ("KSampler", "KSamplerAdvanced", "SamplerCustom", "SamplerCustomAdvanced")
#: The highest percent a run says before ComfyUI reports the graph finished:
#: 100 % means the result is there, never "the last sampling step ran" (the
#: decode and the save still follow — long for a video).
_BEFORE_DONE = 99


def _pass_steps(node: dict) -> Optional[int]:
    """The steps one sampling pass runs, read from its own inputs: a
    KSamplerAdvanced runs its slice ``start_at_step``..``end_at_step`` of
    ``steps``; None when the graph does not say (a linked value, a custom
    sampler fed sigmas)."""
    inp = node.get("inputs") or {}
    steps = inp.get("steps")
    if isinstance(steps, bool) or not isinstance(steps, (int, float)) or steps <= 0:
        return None
    if node.get("class_type") == "KSamplerAdvanced":
        start, end = inp.get("start_at_step", 0), inp.get("end_at_step", steps)
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (start, end)):
            return None
        return max(0, int(min(end, steps)) - int(start)) or None
    return int(steps)


class GraphProgress:
    """ONE percent for a whole graph (owner 2026-11-17: "a video goes to
    100 %, falls back to 0 % and the second time it reaches 100 % the video is
    there"). ComfyUI's ``progress`` message is per NODE, so a graph of two
    sampling passes said 0-100 twice. Here every pass is a share of the bar
    by its steps (a pass the graph does not size gets the others' mean), a
    pass that ran is counted whole once the next one starts, and the bar
    never goes back. A node beside the passes that reports progress (a tiled
    decode) holds the bar where it is. A graph with no sampling pass says its
    one progress node's percent. Nothing says more than :data:`_BEFORE_DONE`
    before the graph finished — 100 % is the result.

    THE FINISHING SHARE (owner 2026-11-17: "measured share"): after the last
    pass, the decode and the save still run — long for a video. ``finish`` =
    ``{"share", "seconds"}`` MEASURED on past runs of the same shape (Make's
    :func:`okuro.media.make.finish_of`): the passes then fill the bar up to
    ``1 - share`` and the finishing part moves with the time it has run
    against its measured seconds (:meth:`tick`). Never measured: the passes
    fill the bar and it holds at 99 % while the result is written. Every run
    MEASURES its own two parts (:meth:`times`) for the next one."""

    def __init__(self, graph: dict, finish: Optional[dict] = None,
                 clock: Callable[[], float] = time.monotonic):
        steps = {str(nid): _pass_steps(n) for nid, n in graph.items()
                 if isinstance(n, dict) and n.get("class_type") in _SAMPLING_PASSES}
        known = [w for w in steps.values() if w]
        fill = sum(known) / len(known) if known else 1.0
        self.weight = {nid: float(w or fill) for nid, w in steps.items()}
        self.total = sum(self.weight.values())
        self.ran: set = set()
        self.started: set = set()
        self.current: Optional[str] = None
        self.said = 0
        self.clock = clock
        share = (finish or {}).get("share")
        secs = (finish or {}).get("seconds")
        ok = (isinstance(share, (int, float)) and 0 < share < 1
              and isinstance(secs, (int, float)) and secs > 0 and bool(self.weight))
        self.share = float(share) if ok else None
        self.finish_s = float(secs) if ok else None
        self.t_pass: Optional[float] = None       # the first pass began
        self.t_finish: Optional[float] = None     # every pass ran: decode / save began
        self.t_end: Optional[float] = None        # the graph finished

    @property
    def _top(self) -> float:
        """Where the passes end on the bar."""
        return 100.0 * (1 - self.share) if self.share else 100.0

    def _say(self, pct: float) -> int:
        self.said = max(self.said, max(0, min(_BEFORE_DONE, int(pct))))
        return self.said

    def pct(self, node, value, most) -> int:
        """The bar's percent for ComfyUI's ``progress`` {node, value, max}."""
        frac = max(0.0, min(1.0, float(value or 0) / float(most)))
        node = None if node is None else str(node)
        if node is None and self.weight:
            # a message that names no node: the pass under way, else the
            # first one that has not run
            node = self.current or next((n for n in self.weight if n not in self.ran), None)
        if node in self.weight:
            self._began(node)
            got = sum(self.weight[n] for n in self.ran if n != node) + frac * self.weight[node]
            return self._say(self._top * got / self.total)
        if not self.weight:
            self.said = max(0, min(_BEFORE_DONE, int(100 * frac)))
            return self.said
        return self.said

    def _began(self, node: str) -> None:
        if self.current is not None and self.current != node:
            self.ran.add(self.current)
        self.current = node
        self.started.add(node)
        if self.t_pass is None:
            self.t_pass = self.clock()

    def executing(self, node) -> Optional[int]:
        """ComfyUI's ``executing`` {node}: a pass begins, the finishing part
        begins (every pass ran and another node runs), or — ``None`` — the
        graph finished. Returns a percent to say when the bar moved."""
        if node is None:
            self.t_end = self.clock()
            return None
        node = str(node)
        if node in self.weight:
            self._began(node)
            return None
        if (self.weight and self.t_finish is None and self.started == set(self.weight)):
            if self.current is not None:
                self.ran.add(self.current)
            self.t_finish = self.clock()
            return self._say(self._top) if self.share else None
        return None

    def tick(self) -> Optional[int]:
        """The finishing part's percent now (its time against its measured
        seconds), or None when there is nothing to move: no measured share, or
        the finishing part has not begun."""
        if self.share is None or self.t_finish is None or self.t_end is not None:
            return None
        part = min(1.0, (self.clock() - self.t_finish) / self.finish_s)
        return self._say(self._top + (100.0 - self._top) * part)

    def close(self) -> None:
        """The run's end as its caller saw it (ComfyUI's history said done) —
        when the socket had not read the graph's end yet."""
        if self.t_end is None:
            self.t_end = self.clock()

    def times(self) -> Optional[dict]:
        """This run's MEASURED parts — ``{"sample_s", "finish_s"}`` (the
        passes; decode + save) — or None when the run did not show both."""
        if None in (self.t_pass, self.t_finish, self.t_end):
            return None
        return {"sample_s": round(self.t_finish - self.t_pass, 1),
                "finish_s": round(self.t_end - self.t_finish, 1)}


def _default_ws_connect(url: str):
    import websocket  # websocket-client
    return websocket.create_connection(url, timeout=5)


#: Seconds between two tries to open the progress socket (a runtime door may
#: still be starting its runtime when a run begins).
_WS_RETRY_S = 1.0


def _is_ws_timeout(exc: BaseException) -> bool:
    """A socket timeout is SILENCE (ComfyUI loading weights sends nothing for
    many seconds), not the end of the run. MEASURED 2026-10-17: every run that
    really loaded its model recorded no start/run time because the relay ended
    on the first 5 s timeout."""
    if isinstance(exc, TimeoutError):          # socket.timeout is TimeoutError
        return True
    try:
        import websocket
    except ImportError:  # pragma: no cover - websocket-client is a dependency
        return False
    return isinstance(exc, websocket.WebSocketTimeoutException)


def _logs_root() -> Path:
    return Path(os.environ.get("OKURO_ENGINE_LOG_DIR", str(okuro_home() / "logs")))


def _explicit_endpoints() -> tuple[str, ...]:
    """Operator-configured endpoints okuro GENERATES on.

    Source of truth is okuro's config — ``conventions.comfyui.generate.endpoint``
    (or ``endpoints``) in ``~/.okuro/config.yaml``, read the same way by the
    daemon and the orchestrator. ``OKURO_COMFYUI_ENDPOINTS`` (comma-separated)
    still overrides it for a one-shot shell run.

    Deliberately NOT ``conventions.comfyui.governed``: okuro may govern a
    ComfyUI (free its VRAM, unload it when idle — gpu_governor) without
    generating on it. Nothing configured → okuro launches its own install.
    """
    env = os.environ.get("OKURO_COMFYUI_ENDPOINTS", "").strip()
    if env:
        return tuple(u.strip().rstrip("/") for u in env.split(",") if u.strip())
    try:
        from okuro.inference.gpu_governor import generate_comfyui

        cfg = generate_comfyui()
    except Exception:  # noqa: BLE001 — unreadable config = nothing configured
        cfg = None
    return tuple(cfg["endpoints"]) if cfg else ()


#: Rollback switch to the pre-P3 path (Studio launches its own ComfyUI on a
#: free port): env ``OKURO_COMFY_OWN_SPAWN=1`` or ``conventions.comfyui.studio.own_spawn: true``.
ENV_OWN_SPAWN = "OKURO_COMFY_OWN_SPAWN"
#: okuro's ComfyUI runtime instances (comfy_service): systemd units by this prefix.
_INSTANCE_UNIT_PREFIX = "okuro-comfyui@"


def _own_spawn_forced(conv: Optional[dict] = None) -> bool:
    env = os.environ.get(ENV_OWN_SPAWN, "").strip().lower()
    if env:
        return env in ("1", "true", "yes", "on")
    try:
        from okuro.inference.gpu_governor import _conv

        return bool(_conv("comfyui.studio.own_spawn", False, conv))
    except Exception:  # noqa: BLE001 — unreadable config: not forced
        return False


def studio_runtimes(conv: Optional[dict] = None) -> list:
    """Every runtime instance Studio generates on, one per GPU, in GPU order:
    ``{"name", "endpoint", "gpu", "upstream"}`` — the door (endpoint) and the
    ComfyUI port (upstream) of each ``gpu.runtimes`` entry that runs okuro's
    ComfyUI install (``systemd-user``, target ``okuro-comfyui@…``, ``manage:
    full``). A door starts its runtime on demand under the runtime's lease.
    Empty when none is configured or the rollback switch
    (:data:`ENV_OWN_SPAWN`) is on."""
    if _own_spawn_forced(conv):
        return []
    try:
        from okuro.inference.runtimes import FULL, SYSTEMD_USER, runtimes_config

        specs = runtimes_config(conv)
    except Exception:  # noqa: BLE001 — unreadable config: no runtime
        return []
    out, seen = [], set()
    for spec in sorted((s for s in specs if s.gpu is not None), key=lambda s: int(s.gpu)):
        if (spec.backend != SYSTEMD_USER or not spec.target.startswith(_INSTANCE_UNIT_PREFIX)
                or spec.manage != FULL or int(spec.gpu) in seen):
            continue
        door = spec.door_addr()
        if not door:
            continue
        host = "127.0.0.1" if door[0] in ("0.0.0.0", "", "::") else door[0]
        seen.add(int(spec.gpu))
        out.append({"name": spec.name, "endpoint": f"http://{host}:{door[1]}",
                    "gpu": int(spec.gpu), "upstream": spec.upstream})
    return out


def studio_runtime(gpu_index: int, conv: Optional[dict] = None) -> Optional[dict]:
    """The runtime instance Studio generates on for ``gpu_index`` (one of
    :func:`studio_runtimes`), or None."""
    return next((rt for rt in studio_runtimes(conv) if rt["gpu"] == int(gpu_index)), None)


#: A runtime whose ComfyUI queue cannot be read counts as this busy.
_QUEUE_UNKNOWN = 10 ** 6
#: The worker slot of the Make line running this job (0, 1, …): a pick tries
#: the slot's own card first — two jobs at once land on two GPUs. None = GPU
#: order (one job at a time; anything outside Make).
_PREFERRED_SLOT: contextvars.ContextVar = contextvars.ContextVar("okuro_comfy_slot",
                                                                 default=None)


@contextlib.contextmanager
def preferred_slot(slot):
    """Inside: picks start at worker ``slot``'s card (see :func:`pick_runtime`)."""
    token = _PREFERRED_SLOT.set(slot)
    try:
        yield
    finally:
        _PREFERRED_SLOT.reset(token)


#: Inside a Make worker: "does another job of this line wait that could run
#: NOW on another card?" (MakeQueue sets it per job). When the pick can only
#: queue behind a runtime busy with another job (pick_runtime step 3) and this
#: answers True, the run is handed BACK to its line instead (ComfyNoGpuRoom,
#: explain ``busy``): its worker takes that other job. Measured 2026-11-16
#: (red, two workers): a 39.8 GB clip that only GPU0 holds waited 633.8 s in
#: GPU0's door while a 19.7 GB clip that fits GPU1 waited in line behind it —
#: GPU1 idle 10.4 min.
_HAND_BACK: contextvars.ContextVar = contextvars.ContextVar("okuro_comfy_hand_back",
                                                            default=None)


@contextlib.contextmanager
def hand_back_when(others_waiting: Optional[Callable[[], bool]]):
    """Inside: a pick that would queue behind a busy runtime hands the run
    back when ``others_waiting()`` is True (see :data:`_HAND_BACK`)."""
    token = _HAND_BACK.set(others_waiting)
    try:
        yield
    finally:
        _HAND_BACK.reset(token)


def _hand_back_wanted() -> bool:
    fn = _HAND_BACK.get()
    if fn is None:
        return False
    try:
        return bool(fn())
    except Exception:  # noqa: BLE001 — unknown: keep the run (the old behaviour)
        logger.debug("hand-back check failed", exc_info=True)
        return False


#: A run picked for a runtime counts there (a CLAIM) from its pick until its
#: prompt is in that runtime's ComfyUI queue — or until it fails or stops
#: before. Claims live in the GPU ledger (inference.db ``runtime_claims``),
#: so EVERY okuro process sees every run headed to a runtime (R1, slotline
#: step 2a: no per-process claims — two processes, the web Make queue and a
#: durable job, picked the same card at 03:42). A claim of a process that is
#: gone, or older than this, no longer counts.
_CLAIM_TTL_S = 3600.0
#: Picks of this process, one at a time: a pick and its claim are one step.
_PICK_LOCK = threading.Lock()
_CLAIMS_LOCK = threading.Lock()
_CLAIM_IDS = itertools.count(1)
_CLAIMS_SCHEMA = ("CREATE TABLE IF NOT EXISTS runtime_claims (name TEXT NOT NULL, claim TEXT "
                  "NOT NULL PRIMARY KEY, pid INTEGER NOT NULL, at REAL NOT NULL)")


def _claims_db():
    """A connection to the GPU ledger's claim table (None: no ledger here)."""
    import sqlite3

    try:
        from okuro.inference.broker import _default_db_path

        con = sqlite3.connect(str(_default_db_path()), timeout=10, isolation_level=None)
        con.execute("PRAGMA busy_timeout=10000")
        con.execute(_CLAIMS_SCHEMA)
        return con
    except Exception:  # noqa: BLE001 — no ledger: no claims (the old per-run behaviour)
        logger.debug("runtime claims: no ledger", exc_info=True)
        return None


def runs_claimed(name: str) -> int:
    """How many runs — of ANY okuro process — are headed to runtime ``name``
    and not yet in its ComfyUI queue (:func:`pick_runtime`'s ``claimed``)."""
    con = _claims_db()
    if con is None:
        return 0
    try:
        with _CLAIMS_LOCK:
            rows = con.execute("SELECT claim, pid, at FROM runtime_claims WHERE name=?",
                               (name,)).fetchall()
            n = 0
            for claim, pid, at in rows:
                if time.time() - float(at) > _CLAIM_TTL_S or not _pid_runs(int(pid)):
                    con.execute("DELETE FROM runtime_claims WHERE claim=?", (claim,))
                    logger.warning("comfy: a run's claim on %s dropped (its process is gone or "
                                   "it never came back)", name)
                    continue
                n += 1
            return n
    finally:
        con.close()


def _pid_runs(pid: int) -> bool:
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def _claim(name: str) -> tuple[str, str]:
    cid = f"{os.getpid()}:{next(_CLAIM_IDS)}:{time.monotonic_ns()}"
    con = _claims_db()
    if con is not None:
        try:
            con.execute("INSERT OR REPLACE INTO runtime_claims (name, claim, pid, at) "
                        "VALUES (?,?,?,?)", (name, cid, os.getpid(), time.time()))
        finally:
            con.close()
    return name, cid


def release_claim(ep: Optional["ComfyEndpoint"]) -> None:
    """Give back the claim ``ep`` carries (its prompt is queued, or the run
    ends); a no-op for an endpoint without one, or one given back already."""
    token = getattr(ep, "_claim", None)
    if token is None:
        return
    ep._claim = None
    _name, cid = token
    con = _claims_db()
    if con is not None:
        try:
            con.execute("DELETE FROM runtime_claims WHERE claim=?", (cid,))
        finally:
            con.close()


def pick_runtime(rts: list, *, need_gb: float = 0.0, broker=None,
                 queued: Optional[Callable[[dict], int]] = None,
                 shared: Optional[Callable[[dict], bool]] = None,
                 start_need: Optional[Callable[[dict], float]] = None,
                 claimed: Optional[Callable[[dict], int]] = None,
                 verdict: Optional[dict] = None) -> dict:
    """Which ComfyUI runtime (one per GPU, in GPU order) a run goes to —
    pinned to a revision or not. Only cards that can hold the run at all
    (``need_gb``) count; among them, in order:

    1. one that is up (its lease is active) and idle (its ComfyUI queue is
       empty) — its model may still be loaded;
    2. one that is not up, on a GPU that admits the run NOW (a cold start
       beats waiting behind another program's queue);
    3. the up one with the shortest queue;
    4. the first.

    Inside a Make worker slot (:func:`preferred_slot`) the order starts at
    the slot's own card: worker 0 tries GPU 0 first, worker 1 GPU 1.

    Steps 1 and 2 first take a card no OTHER program works on now
    (``shared(rt)`` — its GPU busy with another runtime's or model's
    requests), then a shared one. Measured 2026-11-03: a 3D runtime worked
    on GPU0 beside the picture runtime; the same picture took 16 s alone and
    81–131 s shared while GPU1 sat idle.

    A cold start must fit what the runtime BOOKS to start, not only the run's
    files: ``start_need(rt)`` (its start plan, the GPU owner's runtime state)
    counts beside ``need_gb``. Measured 2026-11-04 (red list run, two
    workers): the graph needed ~8 GB, GPU1 admitted 12.7 GB, so worker 1
    cold-started comfyui-gpu1 — whose start books 19.5 GB; the door waited
    for room while every pre-submit call failed ("timed out" at ~11 s,
    "HTTP Error 503: " at ~6 s) instead of waiting in the busy GPU0
    runtime's queue.

    A run this process already sent to a runtime is in that runtime's queue
    only once its POST /prompt is answered — after the door's wait for its
    runtime, the uploads, the components' checks and the door's grow, up to
    ~30 min. ``claimed(rt)`` counts those runs (:func:`runs_claimed`): a
    claimed runtime is not idle (step 1), its claims add to its queue (step
    3), a runtime another run is starting is no free cold start (step 2), and
    with no runtime up the first with the fewest claims (step 4). Measured
    2026-11-05 (MOVA test batch, two workers): twice two runs reached the
    GPU0 runtime's queue in the same second — both picks had read it empty —
    while the GPU1 runtime was idle (02:10, its card shared: worker 1 left
    it) or stopped (02:57: an up idle runtime beats a cold start); the
    queued run waited behind a 25-35 min clip and failed "never started".

    So an idle runtime on a shared card still beats queueing behind a
    claimed or queued one (the order above, kept): the run ahead holds that
    runtime for a whole run (21-49 min per MOVA clip, measured 2026-11-05),
    while sharing slows a run only while the other program works (16 s ->
    81-131 s per picture beside a 3D run, 2026-11-03) and leaves no card
    idle.

    No broker, or unreadable broker state: the first (GPU order). Measured
    2026-11-01: every Make run passed GPU 0, so the second GPU's ComfyUI got
    no Make work in 14 days while GPU 0 was full or busy.

    ``verdict`` (a dict, filled in): ``step`` = which rule picked (1-4 as
    above, 0 = no choice), so a caller can tell "free now" (1, 2) from "queues
    behind another run" (3) and "waits for room" (4)."""
    out = verdict if verdict is not None else {}
    out["step"] = 0
    slot = _PREFERRED_SLOT.get()
    if slot and len(rts) > 1:
        k = int(slot) % len(rts)
        rts = list(rts[k:]) + list(rts[:k])
    if len(rts) < 2 or broker is None:
        return rts[0]
    try:
        from okuro.inference.runtimes import RUNTIME_PREFIX

        up = {str(getattr(ln, "model_id", "")) for ln in broker.active_leases()}
        room = {int(rt["gpu"]): broker.free_report(int(rt["gpu"])) for rt in rts}
    except Exception:  # noqa: BLE001 — no broker state: GPU order
        logger.debug("runtime pick: broker unreadable", exc_info=True)
        return rts[0]
    need = float(need_gb or 0.0)

    def card(rt) -> float:
        r = room[int(rt["gpu"])]
        return float(r.get("total_gb") or 0.0) - float(r.get("reserve_gb") or 0.0)

    holds = [rt for rt in rts if card(rt) >= need] or rts
    running = [rt for rt in holds if f"{RUNTIME_PREFIX}{rt['name']}" in up]

    def sent(rt) -> int:
        try:
            return int(claimed(rt) or 0) if claimed else 0
        except Exception:  # noqa: BLE001 — unknown: none
            return 0

    claims = {rt["name"]: sent(rt) for rt in holds}
    waiting = {rt["name"]: (queued(rt) if queued else 0) + claims[rt["name"]] for rt in running}

    def busy(rt) -> bool:
        try:
            return bool(shared(rt)) if shared else False
        except Exception:  # noqa: BLE001 — unknown: not shared
            return False

    crowded = {rt["name"]: busy(rt) for rt in holds}

    def cold(rt) -> float:
        """What a cold start of ``rt`` must find free now: the run's files,
        or the runtime's own start booking when that is more."""
        try:
            booked = float(start_need(rt) or 0.0) if start_need else 0.0
        except Exception:  # noqa: BLE001 — unknown: the run's files only
            booked = 0.0
        return max(need, booked)

    for alone in (True, False):
        for rt in running:
            if waiting[rt["name"]] == 0 and crowded[rt["name"]] != alone:
                out["step"] = 1
                return rt
        for rt in holds:
            if (rt not in running and crowded[rt["name"]] != alone and not claims[rt["name"]]
                    and float(room[int(rt["gpu"])].get("admissible_gb") or 0.0) >= cold(rt)):
                out["step"] = 2
                return rt
    if running:
        out["step"] = 3
        return min(running, key=lambda rt: waiting[rt["name"]])
    out["step"] = 4
    return min(holds, key=lambda rt: claims[rt["name"]])


def isolated_input_name(name: str) -> str:
    """The name an ISOLATED run uploads an input under: the file's own name
    plus a token of this run, extension kept. The runtimes share one input
    folder and an isolated run deletes the inputs it uploaded once it is done
    (``_forget_isolated``). Measured 2026-11-16: three red clips from one
    start image uploaded the SAME name; the first to finish (on GPU0) deleted
    it and the next (on GPU1) was refused by ComfyUI — "Invalid image file",
    HTTP 400."""
    import uuid

    p = Path(str(name))
    return f"{p.stem}-{uuid.uuid4().hex[:12]}{p.suffix}"


def endpoint_source() -> dict:
    """Where Studio's ComfyUI endpoint comes from right now, and which
    instance okuro governs (status surfaces)."""
    env = os.environ.get("OKURO_COMFYUI_ENDPOINTS", "").strip()
    eps = _explicit_endpoints()
    try:
        from okuro.inference.gpu_governor import governed_comfyui

        gov = governed_comfyui()
    except Exception:  # noqa: BLE001
        gov = None
    rt = studio_runtime(0)
    return {"endpoints": list(eps),
            "source": "env OKURO_COMFYUI_ENDPOINTS" if env else (
                "config" if eps else (f"runtime {rt['name']}" if rt else "own install")),
            "governed": gov["endpoint"] if gov else None}


class ComfyAdapter:
    """Run generations on okuro's OWN coupled ComfyUI.

    okuro ships ComfyUI as a side-service (installed by comfy_install) and owns
    its lifecycle: this adapter reconnects to okuro's running instance or
    launches it under a broker VRAM lease, then submit→poll→fetch. It never
    scans for / reuses a foreign ComfyUI — an explicit OKURO_COMFYUI_ENDPOINTS
    hook is the only way to target an externally-managed instance. All I/O
    collaborators are injectable so the lifecycle is unit-testable.
    """

    def __init__(
        self,
        broker: Broker,
        *,
        http_get: Optional[Callable[[str], dict]] = None,
        http_get_bytes: Optional[Callable[[str], bytes]] = None,
        http_post: Optional[Callable[[str, dict], dict]] = None,
        http_upload: Optional[Callable[[str, str, bytes], dict]] = None,
        spawn: Optional[Callable] = None,
        ws_connect: Optional[Callable[[str], object]] = None,
        sleep: Optional[Callable[[float], None]] = None,
        clock: Optional[Callable[[], float]] = None,
        detection: Optional[Callable[[], dict]] = None,
        registry=None,
        home: Optional[Path] = None,
        endpoints: Optional[tuple[str, ...]] = None,
        health_timeout_s: float = _HEALTH_TIMEOUT_S,
        gen_timeout_s: float = _GEN_TIMEOUT_S,
        poll_interval_s: float = _POLL_INTERVAL_S,
        queue_timeout_s: float = _QUEUE_TIMEOUT_S,
        breaker=None,
    ):
        self._broker = broker
        #: the start guard's failure memory for okuro's own ComfyUI spawn
        #: (inference/start_guard; the shared one unless injected)
        self._start_breaker = breaker
        self._get = http_get or _default_get
        self._get_bytes = http_get_bytes or _default_get_bytes
        self._post = http_post or _default_post
        self._post_headers = http_post is None or _takes_headers(http_post)
        self._post_timeout = http_post is None or _takes_headers(http_post, "timeout")
        #: the /prompt POST is cancellable (okuro's own HTTP; an injected one
        #: — a test's fake — is called as it is)
        self._post_cancellable = http_post is None
        #: the door's first GET (its runtime's start) is cancellable too
        self._get_cancellable = http_get is None
        self._upload = http_upload or _default_upload
        self._spawn = spawn or _default_spawn
        self._ws_connect = ws_connect or _default_ws_connect
        self._sleep = sleep or time.sleep
        self._clock = clock or time.time
        self._detection = detection or self._real_detection
        # Durable registry tracks okuro's OWN running ComfyUI (endpoint+pid), so
        # a fresh process reconnects to it instead of launching a second one.
        if registry is None:
            from okuro.inference.engine_registry import EngineRegistry
            registry = EngineRegistry(getattr(broker, "db_path", None))
        self._registry = registry
        # Where okuro's own ComfyUI lives (comfy_install home) — None = default.
        self._home = home
        # Explicit operator hooks only; None = read the env (no default scan).
        self._endpoints = _explicit_endpoints() if endpoints is None else endpoints
        self.health_timeout_s = health_timeout_s
        #: floor of every run's execution budget (:func:`execution_budget`)
        self.gen_timeout_s = gen_timeout_s
        self.poll_interval_s = poll_interval_s
        self.queue_timeout_s = queue_timeout_s
        self._owned: list[ComfyEndpoint] = []

    # -- gates -----------------------------------------------------------------

    @staticmethod
    def _real_detection() -> dict:
        # Same source engine.py's edition gate uses — real GPU capabilities.
        from okuro.capability import capabilities
        return capabilities()

    def _edition_gate(self) -> None:
        from okuro.ai_models.edition import detect_edition, local_inference_enabled
        detection = self._detection()
        if not local_inference_enabled(detection):
            raise ComfyUnavailable(
                f"local inference is off on okuro-{detect_edition(detection)} "
                f"(no local GPU); the ComfyUI image/video engine is disabled")

    @staticmethod
    def _license_gate(license: Optional[dict], org_revenue_usd: Optional[float],
                      *, family: Optional[str], base_model: Optional[str]) -> dict:
        """Commercial licence gate. Hard-blocks only when a COMMERCIAL context is
        declared (``org_revenue_usd`` given) and the model isn't cleared for it —
        a paying org must not run a non-commercial / over-cap model. Personal use
        (no revenue declared) is never hard-blocked: a non-commercial licence
        still permits personal, non-commercial generation, so ``g['reason']`` is
        surfaced as an advisory instead (per the product decision: flag
        non-commercial behind a warning, don't wall it off).

        The block decision itself lives in ``licensing.blocks()`` — the single
        canonical source enforcement routes through; ``gate()`` is called here
        only for the advisory ``reason``/return payload."""
        from okuro.ai_models import licensing
        g = licensing.gate(license, org_revenue_usd, family=family, base_model=base_model)
        if licensing.blocks(license, org_revenue_usd, family=family, base_model=base_model):
            raise ComfyLicenseBlocked(g["reason"], g)
        return g

    @staticmethod
    def _territory_gate(license: Optional[dict]) -> None:
        """A licence that grants no use in the declared territory blocks the
        run (``licensing.territory_gate``, read from the licence record)."""
        if not license:
            return
        from okuro.ai_models import licensing
        tg = licensing.territory_gate(license)
        if tg["restricted"] and not tg["allowed"]:
            raise ComfyLicenseBlocked(licensing.READING + str(tg["reason"]),
                                      {"available": False, "territory": tg["territory"],
                                       "reason": tg["reason"],
                                       "disclaimer": licensing.DISCLAIMER})

    # -- endpoint resolution ---------------------------------------------------

    def _probe(self, endpoint: str) -> bool:
        try:
            stats = self._get(f"{endpoint}/system_stats")
            return isinstance(stats, dict) and ("system" in stats or "devices" in stats)
        except Exception:
            return False

    def _explicit_hook(self) -> Optional[str]:
        """An operator-configured endpoint that is actually up, or None."""
        for ep in self._endpoints:
            if self._probe(ep):
                logger.info("comfy: using configured ComfyUI at %s", ep)
                return ep
        return None

    def _own_running(self) -> Optional[str]:
        """okuro's own ComfyUI endpoint if it is registered + live, else None."""
        try:
            ep = self._registry.resolve(_OWN_MODEL_ID)
        except Exception:
            ep = None
        if ep and self._probe(ep):
            return ep
        return None

    def _launch(self, *, gpu_index: int, vram_gb: float, caller: str) -> ComfyEndpoint:
        """Launch okuro's OWN provisioned ComfyUI under a broker lease."""
        self._edition_gate()
        from okuro.inference import comfy_install

        home = self._home or comfy_install.comfy_home()
        if not comfy_install.is_installed(home):
            raise ComfyNotInstalled(
                f"okuro's ComfyUI is not installed at {home}. Provision it first: "
                f"comfy_install.install(consent=True) — okuro ships ComfyUI as a "
                f"coupled side-service and will not reuse a foreign instance.")
        # THE START GUARD, before any lease: a spawn whose last starts failed
        # waits out its backoff (inference/start_guard) — no lease, no spawn.
        from okuro.inference import start_guard as G

        guard = getattr(self, "_start_breaker", None) or G.breaker()
        key = G.gpu_key(gpu_index)
        verdict = guard.claim(_OWN_MODEL_ID, key)
        if not verdict.allowed:
            raise ComfyStartFailed(f"okuro's ComfyUI was not started — {verdict.words()}",
                                   cause=verdict.cause, retry_after_s=verdict.retry_after_s,
                                   kind="backing_off")
        port = _free_port()
        endpoint = f"http://{_DEFAULT_HOST}:{port}"
        # This lease lives on THIS process's heartbeat. If the launcher ends
        # first, it expires while ComfyUI keeps its models — the GPU owner then
        # adopts what ComfyUI still holds (own_comfy.reconcile).
        try:
            # R6: a busy GPU is waited for (patient), never a 0 s refusal
            lease = self._broker.acquire(
                _OWN_MODEL_ID, [{gpu_index: vram_gb or _DEFAULT_CKPT_VRAM_GB}], loading=False,
                tier=BURST, caller=caller or "comfy:launch",
                # TTL only has to outlast a heartbeat gap, not a run: the
                # heartbeat thread AND every waiting run (_await_result) renew it
                # each _HEARTBEAT_INTERVAL_S, so a 20-min Best clip keeps it.
                ttl_s=max(_HEARTBEAT_INTERVAL_S * 4, self.gen_timeout_s + 60.0),
                # lease = real use: booked at what ComfyUI holds while it is idle
                settle=True)
        except BaseException:
            if verdict.claimed:
                guard.release(_OWN_MODEL_ID, key)   # never tried: no GPU room
            raise
        from okuro.inference.own_comfy import job_key_of

        job = job_key_of(caller)
        if job and hasattr(self._broker, "start_job"):
            # its first run is a JOB (own_comfy): waiters get the job's ETA
            self._broker.start_job(lease.lease_id, job)
        argv = [str(comfy_install.venv_python(home)), "-s", "main.py",
                "--port", str(port), "--listen", _DEFAULT_HOST]
        cfg = home / "extra_model_paths.yaml"
        if cfg.exists():
            argv += ["--extra-model-paths-config", str(cfg)]
        env = {"CUDA_VISIBLE_DEVICES": str(gpu_index)}
        log_path = _logs_root() / f"comfy-{port}.log"
        try:
            proc = self._spawn(argv, env, home, log_path)
        except Exception as exc:
            self._broker.release(lease.lease_id)
            guard.failed(_OWN_MODEL_ID, key, G.SPAWN, f"failed to spawn ComfyUI: {exc}")
            raise ComfyError(f"failed to spawn ComfyUI: {exc}") from exc
        ep = ComfyEndpoint(endpoint=endpoint, launched=True,
                           pid=getattr(proc, "pid", 0), lease=lease,
                           process=proc, log_path=log_path)
        # restart-clean: the VRAM is held by ComfyUI, which outlives this
        # launcher — tie the lease to ComfyUI's process, not to ours.
        if ep.pid and hasattr(self._broker, "set_holder"):
            try:
                self._broker.set_holder(lease.lease_id, ep.pid)
            except Exception:  # noqa: BLE001 — the owner's reconcile still adopts it
                pass
        try:
            self._await_health(ep)
        except Exception as exc:
            self.shutdown(ep)
            guard.failed(_OWN_MODEL_ID, key, G.classify(str(exc)), str(exc))
            raise
        guard.succeeded(_OWN_MODEL_ID, key)
        ep._hb = threading.Thread(target=self._heartbeat_loop, args=(ep,),
                                  name=f"comfy-hb-{port}", daemon=True)
        ep._hb.start()
        self._owned.append(ep)
        # Publish so other processes reconnect to THIS instance, not a new one.
        try:
            self._registry.register(_OWN_MODEL_ID, endpoint, gpu_index,
                                    ep.pid, lease_id=lease.lease_id, tier=BURST)
        except Exception as exc:  # pragma: no cover - registry is best-effort
            logger.debug("comfy: registry.register failed: %s", exc)
        logger.info("comfy: launched okuro ComfyUI at %s on gpu%d (pid %s)",
                    endpoint, gpu_index, ep.pid)
        return ep

    def _await_health(self, ep: ComfyEndpoint) -> None:
        deadline = self._clock() + self.health_timeout_s
        while self._clock() < deadline:
            proc = ep.process
            if proc is not None and proc.poll() is not None:
                raise ComfyError(f"ComfyUI process exited early (rc={proc.poll()})")
            if self._probe(ep.endpoint):
                return
            self._sleep(_HEALTH_POLL_S)
        raise ComfyError(f"ComfyUI health check timed out after {self.health_timeout_s:.0f}s")

    def _heartbeat_loop(self, ep: ComfyEndpoint) -> None:
        while not ep._stop.wait(_HEARTBEAT_INTERVAL_S):
            proc = ep.process
            if proc is not None and proc.poll() is not None:
                return
            if ep.lease and not self._broker.heartbeat(ep.lease.lease_id):
                return

    def _queued(self, rt: dict) -> int:
        """Prompts running + pending in a runtime's ComfyUI (its own port —
        never the door, which would start it); unreadable = very busy."""
        try:
            q = self._get(f"{str(rt['upstream']).rstrip('/')}/queue") or {}
            return len(q.get("queue_running") or []) + len(q.get("queue_pending") or [])
        except Exception:  # noqa: BLE001 — starting, hung or gone: not idle
            return _QUEUE_UNKNOWN

    def _shared(self) -> Callable[[dict], bool]:
        """``shared(rt)``: does ANOTHER program work on ``rt``'s GPU right now —
        another runtime with requests in flight (the GPU owner's runtime
        state), or a language model with requests in flight on a lease there
        (the broker)? Unknown counts as not shared."""
        try:
            from okuro.inference.runtimes import RUNTIME_PREFIX, read_runtime_state

            runtimes = (read_runtime_state() or {}).get("runtimes") or []
        except Exception:  # noqa: BLE001 — no state: runtimes say nothing
            runtimes, RUNTIME_PREFIX = [], "runtime:"
        try:
            leases = list(self._broker.active_leases())
        except Exception:  # noqa: BLE001 — no broker state: leases say nothing
            leases = []

        def shared(rt: dict) -> bool:
            gpu = int(rt["gpu"])
            for r in runtimes:
                if (r.get("gpu") == gpu and r.get("name") != rt["name"]
                        and r.get("state") == "running" and int(r.get("in_flight") or 0) > 0):
                    return True
            for ln in leases:
                if int(getattr(ln, "gpu_index", -1)) != gpu:
                    continue
                if str(getattr(ln, "model_id", "")).startswith(RUNTIME_PREFIX):
                    continue                     # a runtime: its state above says it
                try:
                    if int(self._broker.in_flight(ln.lease_id)) > 0:
                        return True
                except Exception:  # noqa: BLE001 — unknown: not busy
                    continue
            return False
        return shared

    def _start_need(self) -> Callable[[dict], float]:
        """``start_need(rt)``: the GB a cold start of ``rt`` books (its start
        plan in the GPU owner's runtime state); 0.0 when unknown."""
        try:
            from okuro.inference.runtimes import read_runtime_state

            rows = {r.get("name"): r for r in (read_runtime_state() or {}).get("runtimes") or []}
        except Exception:  # noqa: BLE001 — no state: the run's files only
            rows = {}

        def need(rt: dict) -> float:
            return float((rows.get(rt["name"]) or {}).get("start_plan_gb") or 0.0)
        return need

    def _pick(self, rts: list, vram_gb: float, claim: bool = False
              ) -> tuple[dict, Optional[tuple]]:
        """The runtime a run goes to (:func:`pick_runtime`) and, with
        ``claim``, its claim there — taken in the same step, so a second pick
        of this process sees the first run headed there."""
        with _PICK_LOCK:
            verdict: dict = {}
            rt = pick_runtime(rts, need_gb=vram_gb, broker=self._broker, queued=self._queued,
                              shared=self._shared(), start_need=self._start_need(),
                              claimed=lambda r: runs_claimed(r["name"]), verdict=verdict)
            if verdict.get("step") == 3 and _hand_back_wanted():
                # only a busy runtime holds this run, and another job of the
                # line could use a free card now: the run goes back in line
                # (words kept) and this worker takes that job
                logger.info("comfy: %s is busy with another run — handed back to its line",
                            rt["name"])
                raise ComfyNoGpuRoom(
                    f"no GPU room now: {rt['name']} is busy with another job",
                    explain={"busy": True, "runtime": rt["name"], "gpu": rt.get("gpu"),
                             "text": f"{rt['name']} is busy with another job; "
                                     "a job that fits a free card goes first"})
            return rt, (_claim(rt["name"]) if claim else None)

    def resolve_endpoint(self, *, gpu_index: Optional[int] = None, vram_gb: float = 0.0,
                         caller: str = "", runtime_pin: Optional[dict] = None,
                         claim: bool = False) -> ComfyEndpoint:
        """Target okuro's own ComfyUI: a Recipe pinned to a ComfyUI revision
        (``runtime_pin.comfyui_revision``) goes to THAT revision's runtime
        door — before any other choice, an operator hook included, since
        another ComfyUI would break the pin; an unknown / retired revision
        raises :class:`~okuro.inference.comfy_revisions.RevisionError`. Else
        (no revision pinned, or the pinned one is the install unpinned runs
        use) exactly as before. A revision has a runtime per GPU, and so has
        the install: the run picks one (:func:`pick_runtime` — up and idle,
        else room for ``vram_gb`` now); ``gpu_index`` names one GPU instead
        (None = any). Unpinned: an explicit operator hook, else the GPU's
        runtime instance (its door — started on demand, leased by the
        runtime manager), else (no instance configured, or the rollback
        switch on) the registered running own-spawn, else launch it. Never
        reuses an auto-discovered foreign ComfyUI.

        ``claim``: a picked runtime's endpoint carries a claim there
        (:func:`runs_claimed`) — the caller submits through it and gives it
        back (:func:`release_claim`) once the prompt is queued or the run
        ends. Only a pick claims; a named GPU or an explicit hook does not."""
        if runtime_pin:
            from okuro.inference import comfy_revisions

            rev = comfy_revisions.route(runtime_pin)
            if rev is not None:
                rt, token = self._pick(rev["runtimes"], vram_gb, claim)
                logger.info("comfy: revision %s at %s on gpu%s (pinned)", rev["revision"],
                            rt["endpoint"], rt.get("gpu"))
                return ComfyEndpoint(endpoint=rt["endpoint"], launched=False, runtime=rt["name"],
                                     _claim=token)
        hook = self._explicit_hook()
        if hook is not None:
            return ComfyEndpoint(endpoint=hook, launched=False)
        token = None
        if gpu_index is None:
            rts = studio_runtimes()
            rt, token = self._pick(rts, vram_gb, claim) if rts else (None, None)
        else:
            rt = studio_runtime(gpu_index)
        if rt is not None:
            logger.info("comfy: using runtime %s at %s", rt["name"], rt["endpoint"])
            return ComfyEndpoint(endpoint=rt["endpoint"], launched=False, runtime=rt["name"],
                                 _claim=token)
        gpu = 0 if gpu_index is None else int(gpu_index)
        own = self._own_running()
        if own is not None:
            logger.info("comfy: reconnecting to okuro's ComfyUI at %s", own)
            self._lease_running(gpu_index=gpu, vram_gb=vram_gb, caller=caller)
            return ComfyEndpoint(endpoint=own, launched=False)
        return self._launch(gpu_index=gpu, vram_gb=vram_gb, caller=caller)

    def _lease_running(self, *, gpu_index: int, vram_gb: float, caller: str) -> None:
        """A run on okuro's already-running ComfyUI takes a lease when none is
        active (its launcher may be long gone, or the GPU owner released it
        after an idle unload). Refused like a launch when the GPU has no room."""
        try:
            row = self._registry.lookup(_OWN_MODEL_ID)
        except Exception:  # noqa: BLE001
            row = None
        if not row:
            return
        from okuro.inference.own_comfy import ensure_lease

        lease, created = ensure_lease(
            self._broker, pid=int(row["pid"]), gpu_index=int(row.get("gpu_index") or gpu_index),
            vram_gb=vram_gb or _DEFAULT_CKPT_VRAM_GB, caller=caller or "comfy:run",
            endpoint=str(row.get("endpoint") or "").rstrip("/") or None)
        if created:
            logger.info("comfy: running instance leased again (%s)",
                        getattr(lease, "lease_id", lease))

    def _planned_need(self, ckpt_name: Optional[str], components: Optional[dict]) -> float:
        """GB a run's graph will load: its model files in ComfyUI's model dirs
        x 1.2 (weights + activations). 0.0 when none is readable (the lease
        then falls back to ``_DEFAULT_CKPT_VRAM_GB``)."""
        try:
            from okuro.inference import comfy_install

            root = comfy_install.model_root(self._home) if getattr(self, "_home", None) \
                else comfy_install.model_root()
        except Exception:  # noqa: BLE001
            return 0.0
        wanted: list[tuple[str, str]] = []
        comps = components or {}
        if comps:
            if comps.get("unet"):
                wanted.append(("diffusion_models", comps["unet"]))
            wanted += [("text_encoders", c) for c in comps.get("clip") or [] if c]
            if comps.get("vae"):
                wanted.append(("vae", comps["vae"]))
        elif ckpt_name:
            wanted.append(("checkpoints", ckpt_name))
        return _files_need(root / kind / str(name) for kind, name in wanted)

    def run_home(self, runtime_pin: Optional[dict] = None) -> Path:
        """The ComfyUI home a run of this adapter uses (:func:`run_home`)."""
        return run_home(runtime_pin, getattr(self, "_home", None))

    def _graph_need(self, graph: dict, components_plan: Optional[list] = None,
                    home: Optional[Path] = None) -> float:
        """GB a :meth:`run_graph` load will need, from the model files it loads
        — the rule :meth:`_planned_need` applies to pictures (x 1.2). Media
        Modules name their job but declared no GB, so a FIRST run (no learned
        peak yet) grew the runtime to its worst-case plan (~43 GB). A Recipe's
        components are resolved files (their ``src``); any other loader value
        naming a model file is looked up in the model dirs of ``home`` (the
        run's, :meth:`run_home`; default: this adapter's). 0.0 when none is
        readable (the runtime then plans as before)."""
        paths = [Path(c["src"]) for c in components_plan or [] if c.get("src")]
        covered = {Path(str(c.get(k))).name for c in components_plan or []
                   for k in ("name", "link_name") if c.get(k)}
        names = {v for node in (graph or {}).values() if isinstance(node, dict)
                 for v in (node.get("inputs") or {}).values()
                 if isinstance(v, str) and v.lower().endswith(_MODEL_EXTS)
                 and Path(v).name not in covered}
        if names:
            try:
                from okuro.inference import comfy_install

                root = comfy_install.model_root(home or getattr(self, "_home", None))
                dirs = [d for d in root.iterdir() if d.is_dir()]
            except Exception:  # noqa: BLE001 — no model root: the plan's files only
                dirs = []
            for name in sorted(names):
                hit = next((d / name for d in dirs if (d / name).is_file()), None)
                if hit is not None:
                    paths.append(hit)
        return _files_need(paths)

    def _run_lease(self, ep: ComfyEndpoint) -> Optional[str]:
        """The lease a run on ``ep`` works under: the launch lease, else the
        active lease of okuro's own running instance. None for an explicit
        operator endpoint (not okuro's to account)."""
        broker = getattr(self, "_broker", None)
        if broker is None or not hasattr(broker, "begin_use"):
            return None
        lease = getattr(ep, "lease", None)
        if lease is not None:
            return lease.lease_id
        if getattr(ep, "runtime", None):
            return None             # the runtime's own lease books it (door)
        try:
            if self._explicit_hook() is not None:
                return None
            from okuro.inference.own_comfy import own_leases

            leases = own_leases(broker)
        except Exception:  # noqa: BLE001
            return None
        return leases[0].lease_id if leases else None

    def _lease_of(self, ep: ComfyEndpoint) -> Optional[str]:
        """The lease a waiting run keeps alive by heartbeat: the launch lease,
        else okuro's own running instance's (:meth:`_run_lease`). None for a
        runtime door (its manager heartbeats it) or an operator endpoint."""
        try:
            return self._run_lease(ep) if hasattr(self._broker, "begin_use") else (
                ep.lease.lease_id if getattr(ep, "lease", None) is not None else None)
        except Exception:  # noqa: BLE001
            return None

    def _await_door(self, ep: "ComfyEndpoint", *,
                    should_cancel: Optional[Callable[[], bool]] = None,
                    should_withdraw: Optional[Callable[[], bool]] = None) -> None:
        """A runtime door's runtime is ready before a run's first short call:
        one GET through the door that may wait as long as the door holds a
        start (:func:`door_hold`). The door's own refusal (no GPU room, a
        start that did not finish in time) and a wait that outlives the hold
        are both a GPU wait — :class:`ComfyNoGpuRoom` — never a failure of the
        run. No door (an operator endpoint, okuro's own spawn): nothing.

        A cancel or a withdraw (``should_cancel`` / ``should_withdraw``) cuts
        that wait (:func:`_get_cancellable`): the door gives the start's GPU
        queue place back when no other request waits on it —
        :class:`ComfyCancelled` / :class:`ComfyWithdrawn`."""
        runtime = getattr(ep, "runtime", None)
        if not runtime:
            return
        hold = float(door_hold(runtime) or _DOOR_READY_S)
        url = f"{ep.endpoint}/system_stats"
        halt = _halt_of(should_cancel, should_withdraw)
        try:
            if halt is not None and halt():
                raise ComfyCancelled("cancelled before its runtime was asked for")
            if halt is not None and getattr(self, "_get_cancellable", False):
                _get_cancellable(url, timeout=hold + 30.0, should_cancel=halt)
            elif _takes_headers(self._get, "timeout"):
                self._get(url, timeout=hold + 30.0)
            else:
                self._get(url)
        except ComfyCancelled as exc:
            raise _as_withdrawn(exc, halt)
        except ComfyNoGpuRoom:
            raise
        except (TimeoutError, socket.timeout) as exc:
            raise ComfyNoGpuRoom(f"{runtime}: no GPU room — it did not become ready within "
                                 f"{hold:.0f} s") from exc
        except urllib.error.URLError as exc:
            if isinstance(getattr(exc, "reason", None), (TimeoutError, socket.timeout)):
                raise ComfyNoGpuRoom(f"{runtime}: no GPU room — it did not become ready within "
                                     f"{hold:.0f} s") from exc
            raise

    def object_info(self, endpoint: str) -> dict:
        """The live ComfyUI's node catalogue (GET /object_info).

        Its keys are the node ``class_type``s this ComfyUI can execute. The
        image qualifier and the workflow-designer node-validation both check a
        graph's required nodes against these — a preflight that turns a runtime
        "unknown node" failure into a pre-serve one with a clear reason.
        """
        info = self._get(f"{endpoint}/object_info")
        return info if isinstance(info, dict) else {}

    # -- submit / poll / fetch -------------------------------------------------

    def _submit(self, endpoint: str, graph: dict, client_id: str, *,
                job: Optional[str] = None, need_gb: float = 0.0,
                hold_s: Optional[float] = None, work: Optional[str] = None,
                budget_s: Optional[float] = None, prompt_id: Optional[str] = None,
                should_cancel: Optional[Callable[[], bool]] = None) -> str:
        """POST /prompt. ``job`` / ``need_gb`` declare the load to a runtime
        door (:func:`job_headers`): its lease grows to the job's need first.
        ``hold_s`` = how long that door may hold the load (:func:`door_hold`):
        the POST waits for it, so a grow that needs evictions is never a
        false "timed out" while the door still forwards the run.

        ``work``: the id of the okuro work item this run is (a Make job's id).
        The GPU page reads it back from ComfyUI's queue to name exactly which
        item a runtime is making — the model alone (``job``) is ambiguous as
        soon as two runtimes run the same model.

        ``budget_s``: the run's execution budget, kept in the queue item
        (:data:`BUDGET_KEY`) so a run queued BEHIND it waits that long
        (:meth:`_await_entry`'s queue bound).

        ``prompt_id`` (slotline step 2b, R12): the id okuro chose for this
        prompt — its durable row's (inference/prompt_owner). ComfyUI >= 0.38
        keeps it as its own prompt_id (server.py post_prompt), so a POST whose
        answer is lost (a client timeout after the door relayed) still names
        a prompt okuro can stop; it is in extra_data too
        (:data:`~okuro.inference.prompt_owner.OKURO_PROMPT_KEY`) for an older
        ComfyUI that mints its own. The door sees the owner and the prompt as
        ``X-Okuro-Work`` / ``X-Okuro-Prompt``."""
        payload = {"prompt": graph, "client_id": client_id}
        if prompt_id:
            payload["prompt_id"] = str(prompt_id)
        extra: dict = {}
        if job:
            # ComfyUI keeps extra_data in its own history: it then says which
            # okuro job (engine) ran last — the start estimate's question
            extra["okuro_job"] = str(job)
        if work:
            extra["okuro_work"] = str(work)
        if prompt_id:
            from okuro.inference.prompt_owner import OKURO_PROMPT_KEY

            extra[OKURO_PROMPT_KEY] = str(prompt_id)
        if budget_s:
            extra[BUDGET_KEY] = float(budget_s)
        if extra:
            payload["extra_data"] = extra
        from okuro.inference.gpu_policy import priority_headers

        headers = {**job_headers(job, need_gb, graph=graph),
                   **work_headers(work, prompt_id),
                   # a scheduled job's priority (Run tonight: quiet) reaches the door
                   **priority_headers()}
        kw: dict = {}
        if headers and self._post_headers:
            kw["headers"] = headers
        if hold_s and self._post_timeout:
            kw["timeout"] = float(hold_s)
        if should_cancel is not None and getattr(self, "_post_cancellable", False):
            # a door may hold this POST for minutes: a cancel cuts it (LB-2)
            resp = _post_cancellable(f"{endpoint}/prompt", payload, should_cancel=should_cancel,
                                     **kw)
        else:
            resp = self._post(f"{endpoint}/prompt", payload, **kw)
        if not isinstance(resp, dict) or not resp.get("prompt_id"):
            node_errors = (resp or {}).get("node_errors") or (resp or {}).get("error")
            raise ComfyGenerationError(f"ComfyUI rejected the workflow: {node_errors or resp}")
        return resp["prompt_id"]

    def _interrupt(self, endpoint: str, prompt_id: Optional[str] = None) -> None:
        """Stop the executing prompt (best-effort). With ``prompt_id`` the
        interrupt is TARGETED: ComfyUI (>= 0.3.4x; 0.38.2 code-read, server.py
        post_interrupt) stops only that prompt and leaves anyone else's run
        alone."""
        try:
            self._post(f"{endpoint}/interrupt", {"prompt_id": prompt_id} if prompt_id else {})
        except Exception as exc:  # noqa: BLE001 — best-effort
            logger.warning("comfy: interrupt of %s failed: %s", prompt_id or "current", exc)

    def _delete_queued(self, endpoint: str, prompt_id: str) -> None:
        """Remove a PENDING prompt from ComfyUI's queue (POST /queue
        ``{"delete": [id]}``); a no-op for one that is not pending."""
        try:
            self._post(f"{endpoint}/queue", {"delete": [prompt_id]})
        except Exception as exc:  # noqa: BLE001 — best-effort
            logger.warning("comfy: queue delete of %s failed: %s", prompt_id, exc)

    def _abandon(self, endpoint: str, prompt_id: str, phase: Optional[str]) -> None:
        """Leave no orphan: a prompt okuro stops waiting for is taken off the
        GPU — deleted while pending, interrupted while executing. Unknown
        phase: both (delete first, so a prompt that starts in between is
        still caught by the targeted interrupt)."""
        if phase in (None, "pending"):
            self._delete_queued(endpoint, prompt_id)
        if phase in (None, "running"):
            self._interrupt(endpoint, prompt_id)

    # -- the prompt's durable owner (slotline step 2b, R12) ---------------------
    def _book(self):
        """The prompt ledger (inference/prompt_owner) — injectable."""
        book = getattr(self, "_prompt_book", None)
        if book is None:
            from okuro.inference.prompt_owner import PromptBook

            book = PromptBook()
        return book

    def _own_submit(self, ep: "ComfyEndpoint", graph: dict, client_id: str, *, job: str,
                    need_gb: float, work: str, owner: str, take: Optional[str],
                    budget_s: Optional[float],
                    should_cancel: Optional[Callable[[], bool]] = None,
                    should_withdraw: Optional[Callable[[], bool]] = None) -> tuple[str, str]:
        """POST the prompt under its durable row (written FIRST) → ``(row id,
        prompt id)``. A cancel that landed while the run got ready sends
        nothing (p0 S4-18). A POST that fails: refused by the door or by
        ComfyUI (an HTTP answer) = never queued; anything else (a timeout
        after the door relayed, a reset) = maybe queued — the prompt is taken
        off by the id okuro chose, so nothing runs unowned. A cancel while a
        door HOLDS the POST cuts it (:func:`_post_cancellable`): the door
        never relays it, and the row's stop finds nothing or stops what did
        get through.

        ``should_withdraw`` (Make's Pause): the same cut while the POST is
        NOT answered yet — its shot has not reached the runtime, so it gives
        its GPU turn back (:class:`ComfyWithdrawn`). Once the POST is answered
        the prompt is on its runtime and this is never asked again."""
        from okuro.inference import prompt_owner as PO

        if should_cancel is not None and should_cancel():
            raise ComfyCancelled("generation cancelled before it was sent")
        if should_withdraw is not None and should_withdraw():
            raise ComfyWithdrawn("withdrawn before it was sent")
        book = self._book()
        runtime = getattr(ep, "runtime", None)
        rid = book.open(work=work, endpoint=ep.endpoint, runtime=runtime, take=take, owner=owner,
                        upstream=runtime_upstream(runtime))
        halt = _halt_of(should_cancel, should_withdraw)
        try:
            prompt_id = self._submit(ep.endpoint, graph, client_id, job=job, need_gb=need_gb,
                                     hold_s=door_hold(getattr(ep, "runtime", None)), work=work,
                                     budget_s=budget_s, prompt_id=rid,
                                     **({"should_cancel": halt} if halt is not None else {}))
        except BaseException as exc:
            exc = _as_withdrawn(exc, halt)
            if isinstance(exc, ComfyWithdrawn):
                # nothing reached the runtime (the door drops a load whose
                # client left): the row ends ``withdrawn`` now, never an hour
                # later (review B1); a relay that raced the cut is taken off by
                # its id by two looks on timers — this worker slot is free at once
                if getattr(exc, "prompt_maybe_sent", None) is False:
                    book.end(rid, PO.WITHDRAWN)
                else:
                    PO.withdraw(book.row(rid) or {"id": rid, "endpoint": ep.endpoint}, book=book,
                                get=getattr(self, "_get", None),
                                post=getattr(self, "_post", None))
                raise exc
            if isinstance(exc, (ComfyNoGpuRoom, ComfyStartFailed, ComfyDoorRefused,
                                ComfyGenerationError, urllib.error.HTTPError)) \
                    or getattr(exc, "prompt_maybe_sent", None) is False:
                book.end(rid, PO.REFUSED)       # answered, or never sent: not queued
            else:
                PO.stop(book.row(rid) or {"id": rid, "endpoint": ep.endpoint}, book=book,
                        get=getattr(self, "_get", None), post=getattr(self, "_post", None),
                        why=f"its POST failed: {type(exc).__name__}")
            raise exc
        book.queued(rid, prompt_id)
        return rid, prompt_id

    def _await_owned(self, endpoint: str, rid: str, prompt_id: str,
                     should_cancel: Optional[Callable[[], bool]], *, budget: dict,
                     lease_id: Optional[str], whole: bool = True) -> dict:
        """:meth:`_await_entry` for an owned prompt: its row ends ``done``
        when the entry is in, else with what the poll did to it — and a
        prompt the poll left alive (an unexpected error, an interrupt of THIS
        thread) is taken off its runtime before the error goes on."""
        from okuro.inference import prompt_owner as PO

        book = self._book()
        try:
            entry = self._await_entry(endpoint, prompt_id, should_cancel, budget=budget,
                                      lease_id=lease_id) if whole else {
                "outputs": self._await_result(endpoint, prompt_id, should_cancel, budget=budget,
                                              lease_id=lease_id)}
        except BaseException as exc:
            if getattr(exc, "prompt_outcome", None) == PO.FAILED and getattr(exc, "cap_oom", False):
                # step 3b: past the PyTorch cap the GPU owner set for its
                # booking (ComfyUI's own error — never this process's reading
                # of the switch, review B3): it grew past its booking
                raise self._cap_exceeded(book, rid, book.row(rid) or {}, exc) from exc
            if getattr(exc, "prompt_outcome", None) == PO.FAILED:
                book.end(rid, PO.FAILED)          # the runtime ended it itself
            else:
                # the poll's own abandon may not have landed (it swallows a
                # failed call — a door that does not answer, a stale phase):
                # the ONE stop seam reads the queue again, sends what applies
                # and ends the row only once its calls returned; else stop_at
                # stays for the sweep (review LB-1)
                PO.stop(book.row(rid) or {"id": rid, "endpoint": endpoint,
                                          "prompt_id": prompt_id},
                        book=book, get=getattr(self, "_get", None),
                        post=getattr(self, "_post", None),
                        why=f"its run ended: {type(exc).__name__}", gone=PO.STOPPED)
            raise
        book.end(rid, PO.DONE)
        return entry

    def _cap_exceeded(self, book, rid: str, row: dict, exc: BaseException) -> "ComfyCapExceeded":
        """The run grew past its capped booking. Its prompt ends
        ``cap_exceeded`` — the job's next admission books the card's reach
        (Broker._cap_retry) — and, for a durable Make job (owner ``job``) the
        FIRST time, it is a GPU wait: Make re-queues it. A caller with a
        minted work (owner ``call``) has no queue to wait in, and a job that
        hits it again even at the reach fails: both get a plain failure."""
        from okuro.inference import prompt_owner as PO

        work = str(row.get("work") or "")
        again = book.ended(work, PO.CAP_EXCEEDED) > 0
        wait = row.get("owner") == PO.JOB and not again
        book.end(rid, PO.FAILED if again else PO.CAP_EXCEEDED)
        err = _settled(ComfyCapExceeded(
            f"ComfyUI ran out of memory: the run grew past its capped booking"
            + (" again" if again else "") + f": {exc}", status=getattr(exc, "status", None)),
            PO.FAILED if again else PO.CAP_EXCEEDED)
        if wait:
            from okuro.inference.wait_reason import GPU_WAIT

            err.wait_reason = GPU_WAIT
        return err

    def _adoptable(self, work: str, take: str) -> Optional[dict]:
        """A takeover's run (Make resumed the job after its process ended)
        finds the prompt the earlier run sent: the open row of ``work`` with
        the same take, still pending / running on its runtime or finished
        with outputs there — it is collected, never sent again (p0 S4-05).
        Every other open row of the work is taken off its runtime first: one
        live prompt per work."""
        from okuro.inference import prompt_owner as PO

        book = self._book()
        found = None
        for row in book.open_rows(work=work):
            if found is None and row.get("take") == take and row.get("state") == PO.QUEUED:
                pid = str(row.get("prompt_id") or row["id"])
                # read on the runtime's own port: a door GET would start a
                # runtime that stopped meanwhile (review L-0)
                ep = str(row.get("upstream") or row["endpoint"])
                if self._queue_phase(ep, pid) in ("pending", "running") or \
                        self._saved_so_far(ep, pid):
                    book.adopt(str(row["id"]))
                    logger.info("comfy: work %s takes over its prompt %s on %s", work, pid, ep)
                    found = row
                    continue
            PO.stop(row, book=book, get=self._get, post=self._post,
                    why="a new run of its work starts")
        return found

    def _queue_phase(self, endpoint: str, prompt_id: str,
                     ahead: Optional["_QueueAhead"] = None) -> Optional[str]:
        """Where ``prompt_id`` is in ComfyUI's queue: ``"pending"``,
        ``"running"``, ``"gone"`` (in neither list: finished, or lost), or
        None when the queue is unreadable. GET /queue items are
        ``[number, prompt_id, prompt, extra, outputs]``. While pending, the
        runs ahead of it are added to ``ahead`` (:meth:`_note_ahead`)."""
        try:
            q = self._get(f"{endpoint}/queue")
        except Exception as exc:  # noqa: BLE001
            logger.debug("comfy: queue unreadable: %s", exc)
            return None
        if not isinstance(q, dict) or ("queue_running" not in q and "queue_pending" not in q):
            return None

        def has(items) -> bool:
            return any(isinstance(it, (list, tuple)) and len(it) > 1 and it[1] == prompt_id
                       for it in items or [])
        if has(q.get("queue_running")):
            return "running"
        if has(q.get("queue_pending")):
            if ahead is not None:
                self._note_ahead(q, prompt_id, ahead)
            return "pending"
        return "gone"

    def _note_ahead(self, q: dict, prompt_id: str, ahead: "_QueueAhead") -> None:
        """Note in ``ahead`` every run queued before ``prompt_id``: each one
        running, and each pending one with a lower queue number. Its seconds:
        the budget it was submitted with (:data:`BUDGET_KEY`), else its own
        graph's :func:`execution_budget` — None when neither says (a client
        that is not okuro, a graph whose work cannot be read). A run seen once
        stays counted — its time is in the wait. ``ahead.unknown_running``:
        a run of unknown length is executing ahead right now."""
        items = [it for it in (q.get("queue_pending") or [])
                 if isinstance(it, (list, tuple)) and len(it) > 1]
        mine = next((it[0] for it in items if it[1] == prompt_id), None)
        running = [it for it in (q.get("queue_running") or [])
                   if isinstance(it, (list, tuple)) and len(it) > 1 and it[1] != prompt_id]
        before = running + [it for it in items if it[1] != prompt_id and mine is not None
                            and isinstance(it[0], (int, float))
                            and isinstance(mine, (int, float)) and it[0] < mine]
        floor = float(getattr(self, "gen_timeout_s", _GEN_TIMEOUT_S))
        for it in before:
            if it[1] in ahead.budgets:
                continue
            extra = it[3] if len(it) > 3 and isinstance(it[3], dict) else {}
            secs = _num(extra.get(BUDGET_KEY))
            if not secs:
                graph = it[2] if len(it) > 2 and isinstance(it[2], dict) else {}
                b = execution_budget(graph, floor_s=floor)
                secs = None if str(b.get("basis", "")).startswith("floor (work unreadable") \
                    else b["seconds"]
            ahead.budgets[it[1]] = secs
        ahead.unknown_running = any(ahead.budgets.get(it[1]) is None for it in running)

    @staticmethod
    def _where(phase: Optional[str], exec_start: Optional[float]) -> Optional[str]:
        """The phase :meth:`_abandon` acts on: pending until execution was
        seen to start, then running; None when the queue was unreadable."""
        if phase is None:
            return None
        return "pending" if exec_start is None else "running"

    def _await_result(self, endpoint: str, prompt_id: str,
                      should_cancel: Optional[Callable[[], bool]] = None, *,
                      budget: Optional[dict] = None,
                      lease_id: Optional[str] = None) -> dict:
        """The outputs map of ``prompt_id`` (:meth:`_await_entry`)."""
        return self._await_entry(endpoint, prompt_id, should_cancel, budget=budget,
                                 lease_id=lease_id)["outputs"]

    def _await_entry(self, endpoint: str, prompt_id: str,
                     should_cancel: Optional[Callable[[], bool]] = None, *,
                     budget: Optional[dict] = None,
                     lease_id: Optional[str] = None) -> dict:
        """Poll until ``prompt_id`` has outputs; its whole history entry
        (outputs + ComfyUI's status messages). Two clocks, never one:

        * queue wait — submit until ComfyUI starts executing it (GET /queue);
          bounded by ``queue_timeout_s`` plus the budgets of the runs queued
          ahead of it; the clock stands still while a run of unknown length
          executes ahead (:class:`_QueueAhead`).
        * execution — from that start; bounded by ``budget["seconds"]``
          (:func:`execution_budget`; the floor when none is given).

        Either running out (or a cancel) takes the prompt off ComfyUI before
        raising (:meth:`_abandon`). A queue that cannot be read counts as
        executing from submit (the old single clock). ``lease_id`` is
        heartbeated while waiting, so a lease outlives any budget.

        A poll that fails — a read timeout, a reset or refused connection
        (the GPU owner restarting its doors), a door 503 on the GET — is NOT
        the run's failure (slotline step 2b; p0 S4-01/S4-03, measured
        2026-11-16 03:43:04: "make film failed: timed out" while the prompt
        rendered 15 more minutes): the prompt still runs, so the poll is tried
        again in place, bounded by the two clocks above. Every exception
        raised here says what became of the prompt (``prompt_outcome``:
        ``stopped`` / ``failed``), so the caller's row ends right.
        """
        budget = budget or {"seconds": float(getattr(self, "gen_timeout_s", _GEN_TIMEOUT_S)),
                            "basis": "floor"}
        queue_base = float(getattr(self, "queue_timeout_s", _QUEUE_TIMEOUT_S))
        ahead = _QueueAhead()
        held = 0.0                       # queue time while an unknown run ran ahead
        last_seen: Optional[float] = None
        limit = float(budget["seconds"])
        t_submit = self._clock()
        exec_start: Optional[float] = None
        phase: Optional[str] = None
        last_hb = t_submit
        misses = 0
        while True:
            now = self._clock()
            if should_cancel is not None and should_cancel():
                self._abandon(endpoint, prompt_id, self._where(phase, exec_start))
                raise _settled(ComfyCancelled("generation cancelled"), "stopped")
            try:
                hist = self._get(f"{endpoint}/history/{prompt_id}")
                if misses:
                    logger.info("comfy: %s answers again after %d failed poll(s)", prompt_id,
                                misses)
                misses = 0
            except Exception as exc:  # noqa: BLE001 — a failed READ, not the run's end
                misses += 1
                if misses == 1 or misses % 30 == 0:
                    logger.warning("comfy: poll of %s failed (%d in a row, the prompt still "
                                   "runs; trying again): %s: %s", prompt_id, misses,
                                   type(exc).__name__, exc)
                hist = None
            entry = (hist or {}).get(prompt_id)
            if entry:
                status = (entry.get("status") or {})
                if status.get("status_str") == "error":
                    from okuro.inference.comfy_cap import is_cap_oom

                    err = _settled(ComfyGenerationError(
                        f"ComfyUI reported an execution error: {status}"), "failed")
                    # step 3b: PyTorch refused an allocation past okuro's cap —
                    # ComfyUI's own error says so, whatever any switch says
                    err.cap_oom = is_cap_oom(status)
                    err.status = status
                    raise err
                if entry.get("outputs"):
                    return entry
            if exec_start is None and not misses:
                # (a failed poll decides nothing: the queue is read again next round)
                phase = self._queue_phase(endpoint, prompt_id, ahead)
                if phase == "pending" and ahead.unknown_running and last_seen is not None:
                    held += now - last_seen
                last_seen = now
                if phase != "pending":
                    exec_start = t_submit if phase is None else now
                    if phase is not None:
                        logger.info("comfy: %s started after %.0fs in the queue",
                                    prompt_id, now - t_submit)
            if exec_start is None:
                waited = now - t_submit
                queue_bound = queue_base + ahead.seconds()
                if waited - held > queue_bound:
                    self._abandon(endpoint, prompt_id, "pending")
                    raise _settled(ComfyGenerationError(
                        f"generation never started: it waited {waited:.0f}s in ComfyUI's "
                        f"queue (queue bound {queue_bound:.0f}s"
                        + (f" = {queue_base:.0f}s + {queue_bound - queue_base:.0f}s for "
                           f"{len(ahead)} run(s) ahead" if len(ahead) else "")
                        + (f", {held:.0f}s not counted: a run of unknown length ran ahead"
                           if held else "")
                        + ") and was removed from the queue"), "stopped", timeout=True)
            elif now - exec_start > limit:
                self._abandon(endpoint, prompt_id, self._where(phase, exec_start))
                raise _settled(ComfyGenerationError(
                    f"generation timed out: it executed {now - exec_start:.0f}s, {OVER_BUDGET} "
                    f"of {limit:.0f}s ({budget.get('basis')}"
                    + (f", estimate {budget['estimate_s']:.0f}s"
                       if budget.get("estimate_s") else "")
                    + (f", measured {budget['expected_s']:.0f}s"
                       if budget.get("expected_s") else "")
                    + f"), after {exec_start - t_submit:.0f}s in the queue; "
                      f"it was interrupted"), "stopped", timeout=True)
            if lease_id is not None and now - last_hb >= _HEARTBEAT_INTERVAL_S:
                last_hb = now
                try:
                    self._broker.heartbeat(lease_id)
                except Exception as exc:  # noqa: BLE001 — never fails a run
                    logger.debug("comfy: run-lease heartbeat failed: %s", exc)
            self._sleep(self.poll_interval_s)

    def _pump_progress(self, endpoint: str, client_id: str, graph: dict,
                       on_progress: Callable[[dict], None],
                       stop: threading.Event, *, retry_s: float = _WS_RETRY_S,
                       track: Optional[GraphProgress] = None) -> None:
        """Relay ComfyUI /ws progress into ``on_progress`` (Gap C).

        ComfyUI pushes ``progress`` (sampler step value/max) and ``executing``
        (current node) messages over its websocket, keyed to the submitting
        client_id. This translates them to okuro's progress contract
        (``{phase, message, pct}``) — human phrases, never node/graph jargon —
        until the graph finishes or ``stop`` is set (the result landed).

        Silence is not the end: a model load sends nothing for many seconds,
        so a socket timeout keeps listening; a connect that fails (a runtime
        door still starting its runtime) or a socket that closes mid-run is
        tried again every ``retry_s`` until ``stop``. Best-effort: generation
        still completes via /history whatever happens here.
        """
        node_class = {nid: n.get("class_type") for nid, n in graph.items()}
        # one bar for the whole graph, kept across a socket that is opened again
        track = track if track is not None else GraphProgress(graph)
        ws_url = (endpoint.replace("https://", "wss://").replace("http://", "ws://")
                  + f"/ws?clientId={client_id}")
        while not stop.is_set():
            try:
                ws = self._ws_connect(ws_url)
            except Exception as exc:  # noqa: BLE001 — a door may still be starting
                logger.debug("comfy: progress ws connect failed (trying again): %s", exc)
                if stop.wait(retry_s):
                    return
                continue
            try:
                if self._relay(ws, node_class, on_progress, stop, track):
                    return              # the graph finished
            finally:
                try:
                    ws.close()
                except Exception:  # pragma: no cover - defensive
                    pass
            if stop.wait(retry_s):
                return

    @staticmethod
    def _relay(ws, node_class: dict, on_progress: Callable[[dict], None],
               stop: threading.Event, track: Optional[GraphProgress] = None) -> bool:
        """Messages of one open socket -> ``on_progress``. True when the graph
        finished; False when the socket closed before it did. ``track`` turns
        each node's step count into the whole graph's percent
        (:class:`GraphProgress`)."""
        track = track if track is not None else GraphProgress({})
        phrase = "Working…"
        while not stop.is_set():
            try:
                raw = ws.recv()
            except Exception as exc:  # noqa: BLE001
                if _is_ws_timeout(exc):
                    # silence: weights loading, or a long decode — keep
                    # listening; a measured finishing part moves with its time
                    moved = track.tick()
                    if moved is not None:
                        on_progress({"phase": "generate", "message": phrase, "pct": moved})
                    continue
                return False
            if not raw or isinstance(raw, (bytes, bytearray)):
                continue  # binary = preview frames; skip
            try:
                msg = json.loads(raw)
            except (ValueError, TypeError):
                continue
            t, data = msg.get("type"), msg.get("data") or {}
            if t == "progress" and data.get("max"):
                on_progress({"phase": "generate", "message": "Generating…",
                             "pct": track.pct(data.get("node"), data.get("value", 0),
                                              data["max"])})
            elif t == "executing":
                node = data.get("node")
                moved = track.executing(node)
                if node is None:
                    return True  # graph finished
                phrase = _NODE_PHASE.get(node_class.get(str(node)), "Working…")
                on_progress({"phase": "generate", "message": phrase,
                             **({"pct": moved} if moved is not None else {})})
        return True

    def _fetch_images(self, endpoint: str, outputs: dict) -> list[bytes]:
        images: list[bytes] = []
        for node in outputs.values():
            for img in (node.get("images") or []):
                if img.get("type") == "temp":
                    continue  # previews, not the saved result
                if str(img.get("filename", "")).lower().endswith(_VIDEO_EXTS):
                    continue  # a SaveWEBM/SaveVideo file surfaces here — it is a video
                q = urllib.parse.urlencode({
                    "filename": img.get("filename", ""),
                    "subfolder": img.get("subfolder", ""),
                    "type": img.get("type", "output"),
                })
                images.append(self._get_bytes(f"{endpoint}/view?{q}"))
        return images

    def _fetch_videos(self, endpoint: str, outputs: dict) -> list[bytes]:
        """Collect saved video containers from a history ``outputs`` map.

        Video save nodes surface their file under different keys: native
        ``SaveVideo`` under ``videos``, ``SaveWEBM`` under ``images`` (with a
        ``.webm`` filename), VHS ``VideoCombine`` under ``gifs``. Scan all three
        and pull anything with a video extension via ``/view`` (same fetch path
        as images).
        """
        videos: list[bytes] = []
        for node in outputs.values():
            for key in ("videos", "gifs", "images"):
                for f in (node.get(key) or []):
                    if f.get("type") == "temp":
                        continue
                    name = str(f.get("filename", "")).lower()
                    if key == "images" and not name.endswith(_VIDEO_EXTS):
                        continue  # a real image under 'images' — not ours
                    q = urllib.parse.urlencode({
                        "filename": f.get("filename", ""),
                        "subfolder": f.get("subfolder", ""),
                        "type": f.get("type", "output"),
                    })
                    videos.append(self._get_bytes(f"{endpoint}/view?{q}"))
        return videos

    # -- public ----------------------------------------------------------------

    def generate(
        self,
        family: Optional[str],
        plan: dict,
        *,
        ckpt_name: str,
        gpu_index: Optional[int] = None,
        vram_gb: float = 0.0,
        seed: Optional[int] = None,
        width: Optional[int] = None,
        height: Optional[int] = None,
        batch_size: int = 1,
        filename_prefix: str = "okuro",
        license: Optional[dict] = None,
        org_revenue_usd: Optional[float] = None,
        base_model: Optional[str] = None,
        workflow: Optional[dict] = None,
        components: Optional[dict] = None,
        endpoint: Optional[ComfyEndpoint] = None,
        client_id: Optional[str] = None,
        on_progress: Optional[Callable[[dict], None]] = None,
        should_cancel: Optional[Callable[[], bool]] = None,
        timeout_s: Optional[float] = None,
        expected_s: Optional[float] = None,
        work: Optional[str] = None,
    ) -> ComfyResult:
        """Generate from an optimizer ``plan`` on model ``ckpt_name``.

        ``work``: the okuro work item (a Make job id) this run is — sent to
        ComfyUI with the prompt (:meth:`_submit`) so the GPU page names it.

        Gates on edition then commercial licence (when ``license`` is provided),
        fills the graph, resolves an endpoint, and runs submit→poll→fetch.
        ``workflow`` (a Recipe's graph, or a GenerativeWorkflowRegistry row:
        ``graph`` + ``input_map``) is the graph whose declared slots the run
        fills; without one the run is refused (:class:`ComfyNoGraph`) — okuro
        has no built-in graph for any model. Raises
        :class:`ComfyUnavailable` / :class:`ComfyLicenseBlocked` /
        :class:`ComfyNotInstalled` / :class:`ComfyGenerationError`.

        Time limits (every Comfy run, :meth:`_await_result`): queue wait is
        bounded apart; execution gets :func:`execution_budget` — ``timeout_s``
        overrides it, ``expected_s`` (a measured duration) informs it.
        """
        self._edition_gate()
        gate = self._license_gate(license, org_revenue_usd,
                                  family=family, base_model=base_model)
        if seed is None:
            seed = int.from_bytes(os.urandom(4), "big")
        if workflow is None:
            # okuro ships no family graph (Onboarding v2 P5): a model runs
            # through a stored graph — its Recipe's, or a registered one
            raise ComfyNoGraph(
                f"no graph for {ckpt_name!r}: okuro has no built-in graph for any model — "
                "onboard it (a comfy-graph Recipe) or register a workflow for it")
        # A Recipe run (okuro-produce R4) carries its own slot values; a
        # registered workflow fills from the plan alone.
        run_values = dict(workflow.get("values") or {}) if \
            workflow.get("values") is not None else None
        start_path = (run_values or {}).pop("start_image_path", None)
        graph = comfy_registry.apply_plan(
            workflow["graph"], workflow.get("input_map") or {},
            plan=plan, ckpt_name=ckpt_name, seed=seed, width=width, height=height,
            batch_size=batch_size, extra=run_values)

        if not vram_gb:
            # A media bundle carries no VRAM figure (vram_gb 0), and the lease
            # used to fall back to a flat 10 GB for every model — too small for
            # a large diffusion graph, so the booking only caught up after the
            # fact. Plan from the files this graph loads (x 1.2, the ability
            # map's diffusion rule); the lease is settled to real use afterwards.
            vram_gb = self._planned_need(ckpt_name, components)
        # a pick claims its runtime until the prompt is queued (pick_runtime)
        ep = endpoint or self.resolve_endpoint(
            gpu_index=gpu_index, vram_gb=vram_gb, caller=f"comfy:{ckpt_name}", claim=True)
        try:
            # the same wait for a door's runtime as run_graph (the short calls below)
            self._await_door(ep, should_cancel=should_cancel)
            if start_path:
                # A Recipe graph's start picture: uploaded to THIS endpoint, then
                # the graph is filled again with the name ComfyUI stored it under.
                pic = Path(start_path)
                name = self.upload_input(ep.endpoint, pic.name, pic.read_bytes())
                graph = comfy_registry.apply_plan(
                    workflow["graph"], workflow.get("input_map") or {},
                    plan=plan, ckpt_name=ckpt_name, seed=seed, width=width, height=height,
                    batch_size=batch_size, extra={**(run_values or {}), "start_image": name})
            if workflow.get("components_plan"):
                # A Recipe's components (okuro-produce R4b): linked into THIS
                # ComfyUI's okuro model dirs, checked as listed, names filled —
                # a file ComfyUI cannot see fails here, never at load.
                from okuro.inference.recipe_components import ensure_components

                def node_info(cls: str, _ep=ep.endpoint) -> Optional[dict]:
                    info = self._get(f"{_ep}/object_info/{urllib.parse.quote(cls)}")
                    return info.get(cls) if isinstance(info, dict) else None

                graph = ensure_components(graph, workflow["components_plan"],
                                          node_info=node_info, home=self._home)
            cid = client_id or os.urandom(8).hex()
            # The run is IN FLIGHT on ComfyUI's lease: the broker never settles
            # (shrinks) it while a job may still be loading its model.
            use_lease = self._run_lease(ep)
            if use_lease is not None:
                try:
                    self._broker.begin_use(use_lease)
                except Exception:  # noqa: BLE001 — counting never blocks a run
                    use_lease = None
            # Gap C: when a progress sink is given, pump ComfyUI's /ws step progress
            # into it on a side thread for the duration of the run.
            stop = threading.Event()
            pump: Optional[threading.Thread] = None
            if on_progress is not None:
                pump = threading.Thread(
                    target=self._pump_progress,
                    args=(ep.endpoint, cid, graph, on_progress, stop),
                    name="comfy-progress", daemon=True)
                pump.start()
            budget = execution_budget(graph,
                                      floor_s=getattr(self, "gen_timeout_s", _GEN_TIMEOUT_S),
                                      expected_s=expected_s, override_s=timeout_s,
                                      input_map=(workflow or {}).get("input_map"))
            from okuro.inference import prompt_owner as PO

            try:
                # R12/R13: its prompt has an owner — the caller's work, or this call
                rid, prompt_id = self._own_submit(
                    ep, graph, cid, job=(workflow or {}).get("workflow_id") or ckpt_name,
                    need_gb=vram_gb, work=str(work) if work else mint_work(),
                    owner=PO.JOB if work else PO.CALL, take=None,
                    budget_s=budget["seconds"], should_cancel=should_cancel)
                release_claim(ep)        # queued: its queue counts it now
                outputs = self._await_owned(ep.endpoint, rid, prompt_id, should_cancel,
                                            budget=budget, whole=False,
                                            lease_id=use_lease or self._lease_of(ep))["outputs"]
                images = self._fetch_images(ep.endpoint, outputs)
                # a stored graph's clips are found by their file type, never by
                # its node classes (Onboarding v2 P1: no node tables)
                videos = self._fetch_videos(ep.endpoint, outputs)
            finally:
                if use_lease is not None:
                    try:
                        self._broker.end_use(use_lease)
                    except Exception:  # noqa: BLE001
                        pass
                # Stop the progress pump; a ComfyUI we launched keeps its BURST lease
                # and stays warm for the next gen (torn down on shutdown()). A
                # discovered (external) endpoint is not ours to stop.
                stop.set()
                if pump is not None:
                    pump.join(timeout=2.0)
            if not images and not videos:
                raise ComfyGenerationError("workflow completed but produced no output file")
            return ComfyResult(prompt_id=prompt_id, images=images, videos=videos,
                               endpoint=ep.endpoint,
                               meta={"seed": seed, "family": family, "ckpt": ckpt_name,
                                     "license": gate, "launched": ep.launched,
                                     "runtime": getattr(ep, "runtime", None),
                                     "workflow_id": workflow.get("workflow_id"),
                                     **_executed_meta(graph, workflow.get("input_map"))})
        finally:
            release_claim(ep)

    def upload_input(self, endpoint: str, filename: str, data: bytes) -> str:
        """Put one input file (a picture for ``LoadImage``) into ComfyUI's input
        folder; returns the name the graph must reference."""
        resp = self._upload(f"{endpoint}/upload/image", filename, data)
        name = (resp or {}).get("name") or filename
        sub = (resp or {}).get("subfolder") or ""
        return f"{sub}/{name}" if sub else name

    def _forget_isolated(self, endpoint: str, prompt_id: str, outputs: dict,
                         uploaded: list[str]) -> None:
        """Isolated work: once its bytes are fetched, ComfyUI keeps nothing of
        the run — its history entry (which holds the prompt) is deleted, and
        so are its output files (only those under the isolated subfolder) and
        the input files this run uploaded. Best-effort: a failure is logged,
        never raised; Made's sync skips the subfolder whatever is left."""
        from okuro.extensions.isolation import COMFY_SUBFOLDER

        try:
            self._post(f"{endpoint}/history", {"delete": [prompt_id]})
        except Exception as exc:  # noqa: BLE001
            logger.warning("comfy: isolated history entry not deleted: %s", type(exc).__name__)
        # (output, input) folders: first the instance that served THIS run (by
        # its port), then the folders Made indexes
        pairs: list[tuple[Path, Path]] = []
        try:
            import urllib.parse

            from okuro.inference.comfy_service import instance_dirs

            served = instance_dirs(urllib.parse.urlparse(endpoint).port)
            if served is not None:
                pairs.append(served)
        except Exception as exc:  # noqa: BLE001
            logger.warning("comfy: the serving instance's folders are unknown: %s",
                           type(exc).__name__)
        try:
            from okuro.media.made import comfy_output_dirs

            pairs += [(d, d.parent / "input") for _, d in comfy_output_dirs()]
        except Exception:  # noqa: BLE001
            pass
        doomed: list[tuple[Path, Path]] = []
        for node in (outputs or {}).values():
            for items in (node or {}).values():
                for f in items if isinstance(items, list) else ():
                    if not isinstance(f, dict) or not f.get("filename"):
                        continue
                    sub = str(f.get("subfolder") or "")
                    if Path(sub).parts[:1] != (COMFY_SUBFOLDER,):
                        continue
                    for d, _ in pairs:
                        doomed.append((d, d / sub / str(f["filename"])))
        for name in uploaded:
            for _, inp in pairs:
                doomed.append((inp, inp / name))
        for root, p in doomed:
            try:
                if p.resolve().is_relative_to(root.resolve()) and p.is_file():
                    p.unlink()
            except OSError as exc:
                logger.warning("comfy: an isolated file was not deleted: %s", type(exc).__name__)

    def _saved_so_far(self, endpoint: str, prompt_id: str) -> dict:
        """The ``outputs`` map of a run's history entry, or {} (none yet, or
        ComfyUI does not answer). Never raises."""
        if not prompt_id:
            return {}
        try:
            got = self._get(f"{endpoint}/history/{urllib.parse.quote(prompt_id)}") or {}
            return (got.get(prompt_id) or {}).get("outputs") or {}
        except Exception:  # noqa: BLE001
            return {}

    def _fetch_files(self, endpoint: str, outputs: dict) -> list[dict]:
        """Every saved OUTPUT file in a history ``outputs`` map, any kind."""
        out: list[dict] = []
        for node in outputs.values():
            for key, items in (node or {}).items():
                if not isinstance(items, list):
                    continue
                for f in items:
                    if not isinstance(f, dict) or not f.get("filename"):
                        continue
                    if f.get("type", "output") != "output":
                        continue  # previews / temp files are not results
                    q = urllib.parse.urlencode({
                        "filename": f.get("filename", ""),
                        "subfolder": f.get("subfolder", ""),
                        "type": "output",
                    })
                    out.append({"filename": str(f["filename"]), "key": key,
                                "data": self._get_bytes(f"{endpoint}/view?{q}")})
        return out

    def _collect_adopted(self, row: dict, graph: dict,
                         should_cancel: Optional[Callable[[], bool]], *,
                         timeout_s: Optional[float], expected_s: Optional[float],
                         input_map: Optional[dict]) -> ComfyResult:
        """Poll a taken-over prompt (:meth:`_adoptable`) to its end on ITS
        runtime and fetch every file it saved — the run :meth:`run_graph`
        would have made, without sending it again."""
        ep_url, rid = str(row["endpoint"]), str(row["id"])
        prompt_id = str(row.get("prompt_id") or rid)
        budget = execution_budget(graph, floor_s=getattr(self, "gen_timeout_s", _GEN_TIMEOUT_S),
                                  expected_s=expected_s, override_s=timeout_s, input_map=input_map)
        entry = self._await_owned(ep_url, rid, prompt_id, should_cancel, budget=budget,
                                  lease_id=None)
        files = self._fetch_files(ep_url, entry["outputs"])
        from okuro.extensions.isolation import outputs_elsewhere

        if outputs_elsewhere():
            self._forget_isolated(ep_url, prompt_id, entry["outputs"], [])
        if not files:
            raise ComfyGenerationError("the graph completed but saved no file")
        return ComfyResult(prompt_id=prompt_id, images=[], endpoint=ep_url, files=files,
                           meta={"launched": False, "runtime": row.get("runtime"),
                                 "adopted": True, **_executed_meta(graph, input_map),
                                 **load_facts(graph, entry)})

    def run_graph(
        self,
        graph: dict,
        *,
        gpu_index: Optional[int] = None,
        vram_gb: float = 0.0,
        caller: str = "comfy:graph",
        endpoint: Optional[ComfyEndpoint] = None,
        inputs: Optional[dict[str, bytes]] = None,
        client_id: Optional[str] = None,
        on_progress: Optional[Callable[[dict], None]] = None,
        should_cancel: Optional[Callable[[], bool]] = None,
        timeout_s: Optional[float] = None,
        components_plan: Optional[list] = None,
        expected_s: Optional[float] = None,
        input_map: Optional[dict] = None,
        license: Optional[dict] = None,
        org_revenue_usd: Optional[float] = None,
        reuse: Optional[Callable[[str], Any]] = None,
        runtime_pin: Optional[dict] = None,
        work: Optional[str] = None,
        finish: Optional[dict] = None,
        should_withdraw: Optional[Callable[[], bool]] = None,
    ) -> ComfyResult:
        """Run a graph built elsewhere (music, 3D — kinds :meth:`generate`'s
        picture/clip builders do not cover) and fetch EVERY file it saved.

        ``should_withdraw`` (Make's Pause): asked ONLY until the prompt is on
        its runtime — while the door starts the runtime and while it holds the
        POST for the job's GPU turn. True then = the run gives its turn back:
        nothing is sent, the door drops the waiting request (its ticket leaves
        the GPU queue), :class:`ComfyWithdrawn`. A prompt already on its
        runtime runs to its end (only ``should_cancel`` stops it).

        ``runtime_pin`` (a Recipe's): a pinned ComfyUI revision decides the
        endpoint (:meth:`resolve_endpoint`); an unknown / retired one fails
        before anything is sent — also when the caller hands its own
        ``endpoint``.

        ``work`` (a Make job id): sent with the prompt so ComfyUI's queue says
        which okuro work item runs (:meth:`_submit`); the result's
        ``meta["runtime"]`` says which runtime ran it.

        Same gates, endpoint, lease, progress and cancel path as
        :meth:`generate`. ``inputs`` maps a placeholder name used in the graph
        (``{"@input:<name>"}`` as a node input value) to bytes uploaded first;
        the placeholder is replaced by the stored name. ``components_plan``
        (a Recipe's, :func:`okuro.inference.recipe_components.plan_components`)
        is linked into THIS ComfyUI and checked as listed before submit, as in
        :meth:`generate` (the generic Module runner, R7). ``input_map`` (a
        Recipe's) makes the run record read every slot back from the
        submitted graph. Raises :class:`ComfyGenerationError` when nothing
        was saved.

        ``license`` is the licence record of the engine that runs (its
        bundle's, Onboarding v2 P1 W9): the same commercial gate as
        :meth:`generate` (``org_revenue_usd`` declares a commercial use) plus
        the territory gate — keyed on the licence record alone, never on a
        family. A blocked use raises :class:`ComfyLicenseBlocked` before any
        endpoint is resolved.

        ``reuse`` (the caller's store): called with the sha256 of the FINAL
        graph (inputs uploaded, components filled) before anything is
        submitted; a truthy answer (what was already made from this exact
        request) is returned as ``meta["reused"]`` with no files and nothing
        sent. ``meta`` also carries :func:`load_facts` — what the runtime did —
        and, with a progress sink, ``stages_s`` {sample_s, finish_s}: this run's
        passes and its decode + save, MEASURED (:class:`GraphProgress`).
        ``finish`` = the measured finishing share of past runs of this shape
        ({share, seconds}): the bar keeps moving while the result is written.
        """
        if endpoint is not None and runtime_pin:
            from okuro.inference import comfy_revisions

            comfy_revisions.resolve_pin(runtime_pin)
        self._edition_gate()
        self._license_gate(license, org_revenue_usd, family=None, base_model=None)
        self._territory_gate(license)
        # b5: ONE home for this run — the pinned revision's when its Recipe
        # pins one (where the run goes), for the VRAM need and the links
        home = self.run_home(runtime_pin)
        from okuro.inference import prompt_owner as PO

        # R12: every prompt has an owner — the caller's work (a Make job), or
        # this call (a minted work id, R13)
        own_work, owner = (str(work), PO.JOB) if work else (mint_work(), PO.CALL)
        take = PO.take_key(graph, inputs) if work else None
        if work:
            # a takeover's run (Make resumed the job after its process ended)
            # collects the prompt its earlier run sent — never a second one
            adopted = self._adoptable(own_work, take)
            if adopted is not None:
                return self._collect_adopted(adopted, graph, should_cancel, timeout_s=timeout_s,
                                             expected_s=expected_s, input_map=input_map)
        if not vram_gb:
            vram_gb = self._graph_need(graph, components_plan, home=home)
        # a pick claims its runtime until the prompt is queued (pick_runtime)
        ep = endpoint or self.resolve_endpoint(gpu_index=gpu_index, vram_gb=vram_gb,
                                               caller=caller, runtime_pin=runtime_pin,
                                               claim=True)
        try:
            graph = json.loads(json.dumps(graph))
            from okuro.extensions.isolation import outputs_elsewhere

            iso = outputs_elsewhere()
            if iso:
                # isolated work (okuro.extensions.isolation): the files land in the
                # isolated subfolder, which Made's folder sync never indexes, and
                # are deleted below once their bytes are fetched into its store
                isolated_outputs(graph)
            # a runtime door starts its runtime on the first call: wait for it as
            # long as the door may hold one, BEFORE the short calls (uploads, the
            # components' object_info) that would otherwise time out at 10 s
            self._await_door(ep, should_cancel=should_cancel, should_withdraw=should_withdraw)
            stored: dict[str, str] = {}
            for name, data in (inputs or {}).items():
                # an isolated run deletes what it uploaded once done: under a
                # name of its OWN, so it never deletes another run's input
                up = isolated_input_name(name) if iso else name
                stored[f"@input:{name}"] = self.upload_input(ep.endpoint, up, data)
            if stored:
                for node in graph.values():
                    for k, v in list((node.get("inputs") or {}).items()):
                        if isinstance(v, str) and v in stored:
                            node["inputs"][k] = stored[v]
            if components_plan:
                from okuro.inference.recipe_components import ensure_components

                def node_info(cls: str, _ep=ep.endpoint) -> Optional[dict]:
                    info = self._get(f"{_ep}/object_info/{urllib.parse.quote(cls)}")
                    return info.get(cls) if isinstance(info, dict) else None

                graph = ensure_components(graph, components_plan, node_info=node_info,
                                          home=home)
            executed = _executed_meta(graph, input_map)
            if reuse is not None and executed.get("graph_sha256"):
                made = reuse(executed["graph_sha256"])
                if made:
                    return ComfyResult(prompt_id="", images=[], endpoint=ep.endpoint, files=[],
                                       meta={"launched": ep.launched, "reused": made, **executed})
            cid = client_id or os.urandom(8).hex()
            stop = threading.Event()
            pump: Optional[threading.Thread] = None
            track = GraphProgress(graph, finish=finish)
            if on_progress is not None:
                pump = threading.Thread(
                    target=self._pump_progress,
                    args=(ep.endpoint, cid, graph, on_progress, stop),
                    kwargs={"track": track}, name="comfy-progress", daemon=True)
                pump.start()
            budget = execution_budget(graph,
                                      floor_s=getattr(self, "gen_timeout_s", _GEN_TIMEOUT_S),
                                      expected_s=expected_s, override_s=timeout_s,
                                      input_map=input_map)
            prompt_id = ""
            try:
                rid, prompt_id = self._own_submit(
                    ep, graph, cid, job=caller, need_gb=vram_gb, work=own_work, owner=owner,
                    take=take, budget_s=budget["seconds"], should_cancel=should_cancel,
                    should_withdraw=should_withdraw)
                release_claim(ep)        # queued: its queue counts it now
                entry = self._await_owned(ep.endpoint, rid, prompt_id, should_cancel,
                                          budget=budget, lease_id=self._lease_of(ep))
                track.close()           # done: before the files are fetched
                files = self._fetch_files(ep.endpoint, entry["outputs"])
                if iso:
                    self._forget_isolated(ep.endpoint, prompt_id, entry["outputs"],
                                          list(stored.values()))
            except BaseException:
                if iso:
                    # a run that failed, timed out or was stopped keeps nothing
                    # either: what it saved so far goes too (best-effort)
                    self._forget_isolated(ep.endpoint, prompt_id,
                                          self._saved_so_far(ep.endpoint, prompt_id),
                                          list(stored.values()))
                raise
            finally:
                stop.set()
                if pump is not None:
                    pump.join(timeout=2.0)
            if not files:
                raise ComfyGenerationError("the graph completed but saved no file")
            stages = track.times()
            return ComfyResult(prompt_id=prompt_id, images=[], endpoint=ep.endpoint,
                               files=files, meta={"launched": ep.launched,
                                                  "runtime": getattr(ep, "runtime", None),
                                                  **executed, **load_facts(graph, entry),
                                                  **({"stages_s": stages} if stages else {})})
        finally:
            release_claim(ep)

    def shutdown(self, ep: ComfyEndpoint) -> bool:
        """Stop a ComfyUI okuro launched and release its lease. No-op for reused."""
        if not ep.launched:
            return False
        ep._stop.set()
        if ep._hb is not None:
            ep._hb.join(timeout=_TERMINATE_GRACE_S)
        proc = ep.process
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=_TERMINATE_GRACE_S)
            except Exception:
                try:
                    proc.kill()
                except Exception as exc:  # pragma: no cover - defensive
                    logger.debug("comfy kill raised: %s", exc)
        if ep.lease is not None:
            self._broker.release(ep.lease.lease_id)
        try:
            self._registry.unregister(_OWN_MODEL_ID)
        except Exception as exc:  # pragma: no cover - best-effort
            logger.debug("comfy: registry.unregister failed: %s", exc)
        if ep in self._owned:
            self._owned.remove(ep)
        logger.info("comfy: shut down %s", ep.endpoint)
        return True

    def stop_all(self) -> int:
        count = 0
        for ep in list(self._owned):
            if self.shutdown(ep):
                count += 1
        return count
