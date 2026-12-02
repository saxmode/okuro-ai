# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The ABILITY MAP — what this computer can do, as eight abilities
#          (Write, See, Draw, Film, Speak, Listen, Compose, Shape), each with
#          its engines and exactly ONE of four user states: Ready · Getting
#          ready · Can add · Not here. Built from ONE engine source
#          (engine_rows: the bundle store, the built-in voice engines, models
#          served only by a registered runtime), the GPU picture right now,
#          running downloads and the discovery list. Read-only.
# index:
#   ABILITIES / STATE_LABELS / NOT_HERE_TEXT / KEPT_OLD_TEXT
#   class GpuRoom / def gpu_room          (VRAM okuro can get on each card NOW)
#   def recipe_need                       (what a live ComfyUI Recipe's run books — the broker's rule)
#   def engine_speed                      (measured speed, one shape per kind)
#   def is_own                            (an engine the user added from their own files)
#   def bundle_engine                     (one bundle -> one engine row)
#   def builtin_engines                   (Speak / Listen engines that are not bundles)
#   def served_runtimes / live_recipe_engines (registered runtimes; live data Recipes that run)
#   def runtime_engines                   (a model served only by its runtime -> engine row)
#   def engine_rows                       (THE engine source: bundles + built-in + runtimes)
#   def ability_defs                      (the LIVE rows of `modules` — R7; ABILITIES = seed)
#   def ability_map                       (the one call the API and CLI render)
#   def mark_notice_seen                  (the "kept the old one" notice, once)
# AGENT_HEADER_END -->
"""Abilities, their engines, and one honest state each.

**States.** Exactly four, decided in this order:

* **Ready** — at least one engine PASSED its test on this computer AND can run
  now: the card its engine binary supports has room for it once okuro frees
  what it governs (its own idle engines, a governed ComfyUI). A file on disk
  is not enough.
* **Getting ready** — something is under way: a download of a model for this
  ability, a queued or running test, or a proven engine waiting for room on the
  card. ``progress`` is the download fraction when there is one, else None.
* **Can add** — nothing ready or under way, but okuro can set it up: an engine
  on disk that was never tested, or a discovered model of a kind okuro can
  test. ``size_gb`` / ``time_s`` when known (``None`` = not measured yet).
* **Not here** — none of the above. ``message`` is "Needs a stronger graphics
  card" (no local GPU for a GPU-only ability) or "Uses your cloud assistant"
  (a cloud assistant does it). An ability okuro has no way to run locally yet
  and no cloud route for gets reason ``not_yet``: "Not available on this
  computer yet" (approved 2026-09-26).

**A failed engine is never a fifth state.** It only drops out of the count;
the ability keeps whatever the other engines give it. When another engine of
the same ability is Ready, the failure yields a one-time notice "This engine
does not work on your computer. We kept the old one." until it is marked seen.

**Words.** ``label`` / ``message`` / notice text — the ability CARD — are
user-facing and never carry model names or the internal words (bundle, tier,
activation, …); engine rows — with model names — live under ``details``. The
card stays so until the model shelf's screens (M4). Make itself now says
which model ran and why (model shelf M1, owner decision a53b0c2e — it
replaces the 2026-10-14 rule "nothing names an engine okuro picked"):
``media/make.py`` ``MakeJob.pick``.

**The bench (model shelf M1, per Module since M1b).** Every engine row of a
Module carries ``benched`` — the owner's flag for THAT Module
(``ai_models.model_shelf``, owner decision 1c3348c3: a model benched for one
Module still works in another), for every engine kind. A benched engine is
never Quick or Best (okuro's picks) in that Module, like a trial one; it
stays Ready and pickable by hand, and its files are not touched.
"""

from __future__ import annotations

import functools
import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

log = logging.getLogger("okuro.ai_models.abilities")

# --- The eight abilities ------------------------------------------------------

#: (id, user name, bundle capabilities that are engines of it, needs a GPU,
#:  a qualifier exists for its engines)
ABILITIES: tuple[dict, ...] = (
    {"id": "write", "name": "Write", "capabilities": ("llm",), "gpu": True},
    {"id": "see", "name": "See", "capabilities": ("vlm",), "gpu": True},
    {"id": "draw", "name": "Draw", "capabilities": ("image",), "gpu": True},
    {"id": "film", "name": "Film", "capabilities": ("video",), "gpu": True},
    {"id": "speak", "name": "Speak", "capabilities": ("tts",), "gpu": False},
    {"id": "listen", "name": "Listen", "capabilities": ("stt",), "gpu": False},
    {"id": "compose", "name": "Compose", "capabilities": ("music",), "gpu": True},
    {"id": "shape", "name": "Shape", "capabilities": ("3d",), "gpu": True},
)

READY, GETTING_READY, CAN_ADD, NOT_HERE = "ready", "getting_ready", "can_add", "not_here"
STATES = (READY, GETTING_READY, CAN_ADD, NOT_HERE)
STATE_LABELS = {READY: "Ready", GETTING_READY: "Getting ready",
                CAN_ADD: "Can add", NOT_HERE: "Not here"}
NOT_HERE_TEXT = {
    "needs_stronger_gpu": "Needs a stronger graphics card",
    "uses_cloud": "Uses your cloud assistant",
    # An ability okuro cannot run locally yet and has no cloud route for
    # (no engine of it on this computer, none it can test). Wording approved
    # by the owner 2026-09-26 (Q2).
    "not_yet": "Not available on this computer yet",
    # Every engine okuro has for it is under a licence that does not cover the
    # user's country (or the country is not set) — p7 territory gate.
    "licence_territory": "Its licence does not cover your country",
    # Its only engines ran a Recipe on a removed builder (Onboarding v2 P5,
    # owner decision e56ad13f): the model is onboarded again from scratch.
    "reonboard": "Needs to be onboarded again",
}
KEPT_OLD_TEXT = "This engine does not work on your computer. We kept the old one."

#: Engine statuses (internal; the drawer may show them, the card never does).
E_READY, E_WAITING, E_TESTING, E_UNTESTED, E_FAILED, E_INCOMPLETE, E_UNSUPPORTED = (
    "ready", "waiting", "testing", "untested", "failed", "incomplete", "unsupported")
#: Tested and refused by every card, even empty (qualification verdict
#: ``never_fits``): a hardware verdict, not a broken engine.
E_TOO_BIG = "too_big"
#: Its licence grants no use in the user's territory (or the territory is not
#: known): never offered, never run (licensing.territory_gate).
E_NOT_LICENSED = "not_licensed_here"
#: Removed by the user (or the 90-day auto-remove): listed as "Can add again".
E_REMOVED = "removed"
#: Its live Recipe in the Module runs on a runner okuro no longer has (a v0
#: family builder, Onboarding v2 P5): it runs nothing until it is onboarded
#: again. The Recipe row stays (user data).
E_NEEDS_ONBOARDING = "needs_onboarding"
CAN_ADD_AGAIN_TEXT = "Can add again"
#: A pre-test engine ("can get better", p6) the user has not kept yet: tested,
#: listed in Details, NEVER Quick / Best / Auto and never counted for the state.
E_TRIAL = "trial"

#: Discovery categories -> ability, for "Can add" candidates.
_CATEGORY_ABILITY = {"text": "write", "text-abliterated": "write", "vision": "see",
                     "image": "draw", "video": "film", "music": "compose", "3d": "shape"}



def _humanize(name: str) -> str:
    from okuro.ai_models.model_names import humanize

    return humanize(name) or name


def _category_ability(category: Optional[str]) -> Optional[str]:
    """The Module a discovery bucket feeds: okuro's own, else an extension's."""
    cat = str(category or "")
    if cat in _CATEGORY_ABILITY:
        return _CATEGORY_ABILITY[cat]
    from okuro import extensions

    return extensions.category_ability(cat)

_BUILTIN_STAMPS = ".builtin-engines.json"


# --- GPU room right now -------------------------------------------------------

@dataclass
class GpuRoom:
    """VRAM okuro can have on one card now (GB), after freeing what it governs."""

    index: int
    capacity_gb: float
    room_gb: float
    compute_cap: Optional[str] = None
    #: the broker's headroom on this card: ``capacity_gb - headroom_gb`` is
    #: the most any one booking can ever get here (an empty card)
    headroom_gb: float = 0.0
    #: the most one booking can be admitted at with what stays on the card
    #: now (the display, okuro's services, the driver): Broker.reachable_gb
    reach_gb: Optional[float] = None

    @property
    def bookable_gb(self) -> float:
        return max(0.0, self.capacity_gb - self.headroom_gb)

    def to_dict(self) -> dict:
        return {"gpu": self.index, "capacity_gb": round(self.capacity_gb, 1),
                "room_gb": round(self.room_gb, 1), "compute_cap": self.compute_cap}


def gpu_room(detection: Optional[dict] = None, *, broker=None,
             free: Optional[dict] = None, tenants: Optional[dict] = None) -> dict[int, GpuRoom]:
    """Per servable GPU: how much okuro could load there now.

    ``room = min(capacity, smi_free + reclaimable) - headroom`` where
    reclaimable = okuro's own leases on the card (they finish or are evicted
    when idle — a wait, never a block) + governed foreign tenants (ComfyUI,
    freed through its /free endpoint). Everything else holding VRAM — an
    ungoverned process — is NOT reclaimable, so an engine that only fits by
    evicting it is not runnable now. Same admission arithmetic as the broker.
    """
    from okuro.capability import is_servable

    if detection is None:
        from okuro.capability import capabilities

        detection = capabilities()
    if broker is None:
        from okuro.inference.broker import Broker

        broker = Broker()
    if free is None:
        from okuro.capability import gpu_memory_free

        free = gpu_memory_free()
    if tenants is None:
        try:
            tenants = broker.tenants_report()
        except Exception:  # noqa: BLE001 — no report: nothing is reclaimable
            tenants = {}
    try:
        from okuro.inference.placement import gpu_compute_caps

        caps = gpu_compute_caps()
    except Exception:  # noqa: BLE001
        caps = {}
    headroom = float(getattr(broker, "headroom_gb", 2.0) or 0.0)
    out: dict[int, GpuRoom] = {}
    for g in (detection or {}).get("gpus", []) or []:
        if not is_servable(g):
            continue
        idx = int(g.get("index", 0))
        capacity = float(g.get("vram_gb") or 0) - float(g.get("reserve_gb") or 0)
        t = tenants.get(idx) or tenants.get(str(idx)) or {}
        reclaim = sum(float(ln.get("vram_gb") or 0) for ln in t.get("okuro_leases") or [])
        reclaim += sum(float(p.get("used_mb") or 0) / 1024 for p in t.get("external") or []
                       if p.get("governed"))
        smi = free.get(idx)
        avail = capacity if smi is None else min(capacity, float(smi) + reclaim)
        reach = None
        if hasattr(broker, "reachable_gb"):
            try:
                reach = broker.reachable_gb(idx)
            except Exception:  # noqa: BLE001 — unread: no reach, the cap alone
                log.debug("gpu %s: reach unreadable", idx, exc_info=True)
        out[idx] = GpuRoom(idx, capacity, max(0.0, avail - headroom), caps.get(idx),
                           headroom_gb=headroom, reach_gb=reach)
    return out


class _NoPeaks:
    """No peak store here: nothing learned (the floor, capped)."""

    def learned(self, model_id: str) -> None:
        return None


def recipe_runtimes(recipe: dict) -> list:
    """``[(runtime name, GPU), …]`` a live comfy-graph Recipe's run may go to,
    in GPU order — what :meth:`okuro.inference.comfy.ComfyAdapter.
    resolve_endpoint` picks from: the pinned revision's runtimes, else okuro's
    ComfyUI instance on each GPU. Empty: not a comfy-graph Recipe, or no
    runtime can be named (the caller keeps the file floor)."""
    if (recipe or {}).get("runner") != "comfy-graph":
        return []
    try:
        from okuro.inference import comfy_revisions
        from okuro.inference.comfy import studio_runtimes

        rev = comfy_revisions.route(recipe.get("runtime_pin"))
        rts = rev["runtimes"] if rev else studio_runtimes()
        return [(str(rt["name"]), int(rt["gpu"])) for rt in rts if rt.get("gpu") is not None]
    except Exception as exc:  # noqa: BLE001 — an unroutable pin: the run refuses, not this map
        log.debug("recipe %s: runtime unresolved: %s", (recipe or {}).get("id"), exc)
        return []


def recipe_need(recipe: dict, engine_id: str, floor_gb: Optional[float],
                room: dict[int, GpuRoom], *, peaks=None,
                runtime: Optional[Callable[[dict], list]] = None
                ) -> Optional[dict]:
    """What a live comfy-graph Recipe's run books, by the broker's own rule
    (:meth:`okuro.inference.runtimes.ManagedRuntime.load_plan`): the job's
    learned peak on its runtime + headroom, else the file floor, BOTH capped
    at that GPU's bookable VRAM — ComfyUI loads a model part by part and
    offloads what does not fit, so the files' sum never decides alone. A run
    may go to a runtime on each GPU (``runtime`` = :func:`recipe_runtimes`):
    the first plan that fits its GPU's room now, else the first.
    ``{"need_gb", "gpus", "basis"}``; None = no runtime to ask (file floor).

    Measured 2026-10-31: the file floor of MiniMax-H3 (55.25 GB -> 66.3 GB)
    kept its test-proven engine "Waiting for the graphics card" for good, and
    hid Film's start picture, while the broker had learned 43.1 GB on 15 runs.
    """
    where = [w for w in (runtime or recipe_runtimes)(recipe) or [] if w[1] in room]
    if not where:
        return None
    from okuro.inference.gpu_peaks import PeakBook, learned_booking
    from okuro.inference.runtimes import (HEADROOM_GB, JOB_SEP, RUNTIME_PREFIX, bound_to_reach,
                                          job_key)

    try:
        book = peaks if peaks is not None else PeakBook()
    except Exception as exc:  # noqa: BLE001 — no peak store: the floor, capped
        log.debug("peak store unavailable: %s", exc)
        book = None

    def on(name: str, gpu: int) -> dict:
        learned = None
        try:
            # the job name module_runner.run_module declares to the runtime's door
            if book is not None:
                learned = book.learned(
                    f"{RUNTIME_PREFIX}{name}{JOB_SEP}{job_key(f'comfy:{engine_id}')}")
        except Exception as exc:  # noqa: BLE001 — no peak store: the floor, capped
            log.debug("learned peak of %s unreadable: %s", engine_id, exc)
        # the floor stands for the need the run declares (ComfyAdapter._graph_need:
        # its files x 1.2); the broker books max(declared, learned), capped
        gb, basis = learned_booking(float(floor_gb or 0.0), learned, headroom_gb=HEADROOM_GB,
                                    cap_gb=room[gpu].bookable_gb or None)
        # ComfyUI offloads: above what the card can admit with what stays on it,
        # the run books that reach — the GPU owner's own rule (runtimes._reach_bound)
        gb, basis = bound_to_reach(gb, basis, room[gpu].reach_gb)
        return {"need_gb": round(gb, 1), "gpus": [gpu], "basis": f"runtime {name}: {basis}"}

    plans = [on(name, gpu) for name, gpu in where]
    return next((p for p in plans if p["need_gb"] <= room[p["gpus"][0]].room_gb), plans[0])


# --- Speed ------------------------------------------------------------------

def engine_speed(capability: Optional[str], q: Optional[dict]) -> Optional[dict]:
    """The measured speed of one engine, one shape for every kind.

    ``{"metric", "value", "unit", "basis", "at"}``; ``basis`` says what was
    measured: ``test`` (the engine's own test, representative), ``tiny-test``
    (the proof render — not a real job, a floor, never an estimate source on
    its own). ``None`` when nothing was measured.
    """
    q = q or {}
    at = q.get("at")
    if capability in ("llm", "vlm") and q.get("tok_s"):
        return {"metric": "tokens_per_second", "value": q["tok_s"],
                "unit": "tok/s", "basis": "test", "at": at}
    if capability == "image":
        img = q.get("image") or {}
        sp = img.get("speed") or {}
        if sp.get("s_per_picture"):
            return {"metric": "seconds_per_picture", "value": sp["s_per_picture"],
                    "unit": "s", "basis": "test", "at": at,
                    "width": sp.get("width"), "height": sp.get("height"),
                    "steps": sp.get("steps")}
        dry = img.get("dry_render") or {}
        if dry.get("wall_s"):
            return {"metric": "seconds_per_picture", "value": dry["wall_s"], "unit": "s",
                    "basis": "tiny-test", "at": at, "width": dry.get("width"),
                    "height": dry.get("height"), "steps": dry.get("steps")}
    if capability == "video":
        vid = q.get("video") or {}
        sp = vid.get("speed") or vid.get("dry_render") or {}
        if sp.get("wall_s") or sp.get("s_per_clip"):
            return {"metric": "seconds_per_clip",
                    "value": sp.get("s_per_clip") or sp.get("wall_s"), "unit": "s",
                    "basis": "test" if vid.get("speed") else "tiny-test", "at": at,
                    "frames": sp.get("frames"), "width": sp.get("width"),
                    "height": sp.get("height")}
    if capability == "music":
        sp = (q.get("music") or {}).get("speed") or {}
        if sp.get("s_per_piece"):
            return {"metric": "seconds_per_piece", "value": sp["s_per_piece"], "unit": "s",
                    "basis": "test", "at": at, "seconds": sp.get("seconds"),
                    "steps": sp.get("steps")}
    if capability == "3d":
        sp = (q.get("shape") or {}).get("speed") or {}
        if sp.get("s_per_object"):
            return {"metric": "seconds_per_object", "value": sp["s_per_object"], "unit": "s",
                    "basis": "test", "at": at, "octree": sp.get("octree"),
                    "steps": sp.get("steps")}
    if capability in ("tts", "stt"):
        blk = q.get("tts") or q.get("stt") or q
        if blk.get("rtf"):
            return {"metric": "real_time_factor", "value": blk["rtf"], "unit": "x",
                    "basis": "test", "at": at}
    return None


# --- Engine rows ----------------------------------------------------------

def _need_gb(bundle) -> Optional[float]:
    q = bundle.qualification or {}
    if q.get("measured_vram_gb"):
        return float(q["measured_vram_gb"])
    if bundle.capability in ("llm", "vlm", "embed"):
        try:
            return float(bundle.vram_gb)
        except Exception:  # noqa: BLE001
            return None
    # diffusion: weights resident + activations — a coarse floor, labelled
    # as an estimate by the caller.
    gb = bundle.size_gb
    return round(gb * 1.2, 1) if gb else None


def _runnable(bundle, room: dict[int, GpuRoom], detection: Optional[dict],
              plan: Optional[dict] = None) -> dict:
    """Can this engine start now (or after okuro frees what it governs)?

    ``plan`` = what its run books where it runs (:func:`recipe_need`), else
    the bundle's own size. ``never: True`` = no card it runs on could hold
    it even empty: too big, not a wait."""
    need = plan["need_gb"] if plan else _need_gb(bundle)
    if plan:
        allowed = set(plan["gpus"])
    elif bundle.capability in ("llm", "vlm"):
        try:
            from okuro.inference.placement import engine_gpus

            allowed = {int(g["index"]) for g in engine_gpus(bundle.engine, detection or {})}
        except Exception:  # noqa: BLE001
            allowed = set(room)
    else:
        allowed = set(room)
    cards = [room[i] for i in sorted(allowed) if i in room]
    if not cards:
        return {"ok": False, "need_gb": need, "reason": "no graphics card this engine runs on"}
    if need is None:
        return {"ok": True, "need_gb": None, "gpus": [c.index for c in cards],
                "reason": "size unknown — not checked"}
    basis = {"basis": plan["basis"]} if plan else {}
    fits = [c.index for c in cards if c.room_gb >= need]
    if fits:
        return {"ok": True, "need_gb": round(need, 1), "gpus": fits, **basis}
    q = bundle.qualification or {}
    placement = q.get("placement") or {}
    split = not plan and isinstance(placement, dict) and len(placement.get("gpus") or []) > 1
    if split and sum(c.room_gb for c in cards) >= need:
        return {"ok": True, "need_gb": round(need, 1),
                "gpus": [c.index for c in cards], "split": True}
    most = (sum(c.bookable_gb for c in cards) if split
            else max(c.bookable_gb for c in cards))
    if need > most + 1e-6:
        return {"ok": False, "need_gb": round(need, 1), "gpus": [], "never": True, **basis,
                "reason": (f"needs {need:.1f} GB; even an empty graphics card here "
                           f"holds at most {most:.1f} GB")}
    best = max(cards, key=lambda c: c.room_gb)
    return {"ok": False, "need_gb": round(need, 1), "gpus": [], **basis,
            "reason": (f"needs {need:.1f} GB; the most okuro can free now is "
                       f"{best.room_gb:.1f} GB on graphics card {best.index}")}


def bundle_family(bundle) -> Optional[str]:
    """The lineage family of a bundle: its recorded family, else its name's."""
    fam = ((getattr(bundle, "prompting", None) or {}).get("family") or "").lower()
    if fam:
        return fam
    try:
        from okuro.ai_models import lineage as L

        return L.parse(str(bundle.display_name or bundle.id)).family
    except Exception:  # noqa: BLE001
        return None


def is_own(bundle) -> bool:
    """Did the user add this engine from their own files (not okuro's catalog)?"""
    src = getattr(bundle, "source", None) if not isinstance(bundle, dict) else bundle.get("source")
    return bool((src or {}).get("own"))


def bundle_engine(bundle, *, room: dict[int, GpuRoom], detection: Optional[dict],
                  qualifiable: Callable[[Any], bool],
                  territory: Optional[Callable[[], Optional[str]]] = None) -> dict:
    """One registry entry (bundle) as an engine row of its ability.

    ``territory`` returns the user's declared country (read only when a
    bundle's licence is restricted to some countries)."""
    from okuro.ai_models.bundle import activation_state_of
    from okuro.ai_models.completeness import missing_parts

    from okuro.ai_models.better import is_trial

    q = bundle.qualification or {}
    state = activation_state_of(q)
    missing = missing_parts(bundle)
    runnable = None
    trial = is_trial(bundle)
    from okuro.ai_models import licensing

    lic_gate = None
    if licensing.excluded_territories(bundle.license, family=bundle_family(bundle)):
        lic_gate = licensing.territory_gate(
            bundle.license, family=bundle_family(bundle),
            territory=(territory or licensing.declared_territory)())
    if lic_gate is not None and not lic_gate["allowed"]:
        status = E_NOT_LICENSED
    elif trial and state == "activated":
        status = E_TRIAL
    elif not qualifiable(bundle):
        status = E_UNSUPPORTED
    elif state == "activated":
        runnable = _runnable(bundle, room, detection)
        status = (E_READY if runnable["ok"] else
                  E_TOO_BIG if runnable.get("never") else E_WAITING)
    elif state == "pending":
        status = E_TESTING
    elif state == "failed" and q.get("verdict") == "never_fits":
        status = E_TOO_BIG
    elif state == "failed":
        status = E_INCOMPLETE if (q.get("incomplete") or missing) else E_FAILED
    elif missing:
        status = E_INCOMPLETE
    else:
        status = E_UNTESTED
    params = None
    try:
        import re

        m = re.match(r"(\d+(?:\.\d+)?)", bundle.parameters or "")
        params = float(m.group(1)) if m else None
    except Exception:  # noqa: BLE001
        params = None
    return {
        "id": bundle.id,
        "kind": "bundle",
        # what every Make / Studio / ability surface reads: okuro's one
        # model-name humanizer ("Gemma 4 (12B)"); ``id`` stays the identity
        "name": _humanize(bundle.display_name or bundle.id),
        "capability": bundle.capability,
        "status": status,
        "tested_at": q.get("at") if state in ("activated", "failed") else None,
        "error": q.get("error") if state == "failed" else None,
        "missing": missing or q.get("incomplete") or [],
        "added_on": bundle.pulled_at,
        "added_on_basis": bundle.pulled_at_basis,
        "size_gb": bundle.size_gb,
        "params_b": params,
        "speed": engine_speed(bundle.capability, q) if state == "activated" else None,
        "family": ((bundle.prompting or {}).get("family") or None),
        "runnable": runnable,
        "notice_seen_at": q.get("notice_seen_at"),
        "trial": trial,
        # Added by the user from their own files (``okuro models adopt --mine``):
        # chosen by name in Make, never Quick / Best while another engine is Ready.
        "own": is_own(bundle),
        "licence": lic_gate,
        # time to the first readable answer (Write / See), for "best for X"
        "visible": ({k: (q.get("visible") or {}).get(k)
                     for k in ("cold_start_s", "ttv_s", "ttv_cold_s", "visible_ok")}
                    if bundle.capability in ("llm", "vlm") and q.get("visible") else None),
    }


def _builtin_stamps(root: Optional[Path] = None) -> dict:
    from okuro.ai_models.bundle import bundles_root

    path = (Path(root) if root is not None else bundles_root()) / _BUILTIN_STAMPS
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def write_builtin_stamp(engine_id: str, stamp: dict, root: Optional[Path] = None) -> None:
    """Persist one built-in engine's test stamp (beside the bundles it ranks with)."""
    from okuro.ai_models.bundle import bundles_root

    base = Path(root) if root is not None else bundles_root()
    data = _builtin_stamps(base)
    data[engine_id] = stamp
    base.mkdir(parents=True, exist_ok=True)
    tmp = base / (_BUILTIN_STAMPS + ".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    tmp.replace(base / _BUILTIN_STAMPS)


def builtin_engines(root: Optional[Path] = None) -> list[dict]:
    """Speak / Listen engines okuro runs without a bundle (voice stack).

    Each is Ready only after its own test passed (a stamp from
    ``inference.voice_qualify.qualify_builtin_voice``); available but never tested
    is ``untested``. CPU engines need no graphics card.
    """
    stamps = _builtin_stamps(root)
    rows: list[dict] = []
    try:
        from okuro.peer.delivery import tts

        for name in tts.registered_engines():
            spec = tts.engine_spec(name)
            try:
                ok = bool(spec.available())
            except Exception:  # noqa: BLE001
                ok = False
            if not ok:
                continue
            rows.append(_builtin_row(f"tts:{name}", name, "tts", stamps))
    except Exception as exc:  # noqa: BLE001 — no voice stack: no rows
        log.debug("tts engines unavailable: %s", exc)
    try:
        from okuro.voice import whisper_cpu

        if whisper_cpu.is_available():
            rows.append(_builtin_row("stt:faster-whisper", "faster-whisper", "stt", stamps))
    except Exception as exc:  # noqa: BLE001
        log.debug("stt engine unavailable: %s", exc)
    return rows


def _builtin_row(eid: str, name: str, cap: str, stamps: dict) -> dict:
    st = stamps.get(eid) or {}
    passed = st.get("ok") is True
    failed = st.get("ok") is False
    return {
        "id": eid, "kind": "builtin", "name": _humanize(name), "capability": cap,
        "status": E_READY if passed else (E_FAILED if failed else E_UNTESTED),
        "tested_at": st.get("at"), "error": st.get("error") if failed else None,
        "missing": [], "added_on": None, "added_on_basis": None,
        "size_gb": None, "params_b": None,
        "speed": ({"metric": "real_time_factor", "value": st.get("rtf"), "unit": "x",
                   "basis": "test", "at": st.get("at")} if passed and st.get("rtf") else None),
        "runnable": {"ok": True, "reason": "runs without a graphics card"} if passed else None,
        "notice_seen_at": st.get("notice_seen_at"),
    }


def removed_rows(root: Optional[Path] = None) -> list[dict]:
    """Engines the user removed: they stay listed, as "Can add again"."""
    try:
        from okuro.ai_models.space import adopted_here, removed_engines

        tombs = removed_engines(root)
    except Exception as exc:  # noqa: BLE001
        log.debug("removed engines unreadable: %s", exc)
        return []
    return [{
        "id": t["id"], "kind": "bundle", "name": _humanize(t.get("name") or t["id"]),
        "capability": t.get("capability"), "status": E_REMOVED,
        "tested_at": None, "error": None, "missing": [],
        "added_on": t.get("added_on"), "added_on_basis": None,
        "size_gb": t.get("size_gb"), "params_b": None, "speed": None,
        "family": t.get("family"), "runnable": None, "notice_seen_at": None,
        "removed_at": t.get("removed_at"), "label": CAN_ADD_AGAIN_TEXT,
        "comes_back": "linked" if adopted_here(t.get("adopted_from")) else "download",
    } for t in tombs.values() if t.get("id")]


# --- Sources for Getting ready / Can add / Not here ---------------------------

def _pull_jobs() -> list[dict]:
    """Downloads running in THIS process (the web API's pull tray)."""
    try:
        from okuro.web import app as web_app

        with web_app._PULL_LOCK:
            return [dict(j) for j in web_app._PULL_JOBS.values()]
    except Exception:  # noqa: BLE001 — CLI / no web app: none visible here
        return []


def _job_ability(job: dict) -> Optional[str]:
    """Which ability a running download is for: its category / modality, read
    from the job or from the discovery row it was started from."""
    if job.get("ability"):
        return job["ability"]
    cat, modality = job.get("category"), job.get("modality")
    if not (cat or modality) and job.get("catalog_id"):
        try:
            from okuro.db import get_db

            row = get_db().fetchone(
                "SELECT category, modality FROM model_discoveries WHERE catalog_id = ?",
                (job["catalog_id"],))
            if row:
                cat, modality = row["category"], row["modality"]
        except Exception:  # noqa: BLE001
            pass
    ab = _category_ability(cat)
    if ab:
        return ab
    from okuro.ai_models.acquire import capability_for

    cap = capability_for(modality, job.get("task"))
    for a in ABILITIES:
        if cap in a["capabilities"]:
            return a["id"]
    return None


def _discovery_candidates() -> list[dict]:
    """New discovery rows that fit this computer, keyed by ability."""
    try:
        from okuro.db import get_db

        rows = get_db().fetchall(
            "SELECT * FROM model_discoveries WHERE status = 'new' AND fit_gpu IS NOT NULL")
    except Exception as exc:  # noqa: BLE001
        log.debug("discoveries unavailable: %s", exc)
        return []
    from okuro.ai_models.hidden import visible

    return visible(dict(r) for r in rows)   # hidden rows: on no view


def _candidate_testable(ability: str, family: Optional[str]) -> bool:
    """Could okuro bring a discovered model of this ability in? Every model
    can (Onboarding v2 P1, owner rule 7cecaab5): onboarding researches it and
    builds its run artefact, so no family table decides "Can add". The one
    refusal is a licence that excludes this country — a model whose licence
    does not cover it is never offered."""
    from okuro.ai_models import licensing

    return bool(licensing.territory_gate(None, family=family)["allowed"])


def _agy_switched_on() -> bool:
    """agy draws only on an install that switched the route on (Google's
    terms, okuro.system.agy_terms) — off, it covers no "draw"."""
    from okuro.system import agy_terms

    return agy_terms.enabled()


def cloud_abilities() -> set[str]:
    """Abilities a configured cloud assistant covers (for "Uses your cloud assistant")."""
    out: set[str] = set()
    try:
        from okuro.bridge.config import load_config

        providers = (load_config().get("providers") or {})
    except Exception:  # noqa: BLE001
        return out
    for name, p in providers.items():
        if not isinstance(p, dict) or p.get("enabled") is False:
            continue
        if str(p.get("type") or "").startswith("local"):
            continue
        out |= {"write", "see"}
        if name == "antigravity" and _agy_switched_on():
            out.add("draw")
    return out


# --- The map --------------------------------------------------------------

def _seed_order(ability_id: str) -> int:
    ids = [a["id"] for a in ABILITIES]
    return ids.index(ability_id) if ability_id in ids else len(ids)


def ability_defs(modules: Optional[list[dict]] = None) -> list[dict]:
    """The abilities the map lists: every LIVE row of the ``modules`` table
    (okuro-produce R7 — the table is authoritative; ABILITIES is its seed).
    Seed Modules keep ABILITIES' order, new ones follow by position. Each
    def: ``{id, name, capabilities, gpu, seed, module}``. The store
    unreachable -> ABILITIES (the eight seed rows, unchanged)."""
    if modules is None:
        try:
            from okuro.ai_models import recipes as R

            modules = R.list_modules(status=R.LIVE)
        except Exception as exc:  # noqa: BLE001 — no store: the seed abilities
            log.debug("modules unavailable, seed abilities: %s", exc)
            modules = None
    if not modules:
        return [{**a, "seed": True, "module": None} for a in ABILITIES]
    seed = {a["id"] for a in ABILITIES}
    rows = sorted(modules, key=lambda m: (_seed_order(m["id"]), m.get("position") or 0,
                                          m["id"]))
    return [{"id": m["id"], "name": m["label"],
             "capabilities": tuple(m.get("capabilities") or ()), "gpu": bool(m.get("gpu")),
             "seed": m["id"] in seed, "module": m} for m in rows]


# --- Engine sources: bundles, built-in voices, registered runtimes -------------

def served_runtimes(*, conv: Optional[dict] = None) -> dict[str, Any]:
    """name -> RuntimeSpec of every runtime a Recipe's request may be sent to
    now: the owner's own config entries (``conventions.gpu.runtimes``) and
    the data rows he REGISTERED whose answer still verifies for their exact
    spec (:func:`okuro.inference.runtime_data.honoured`). Only runtimes with
    a door count — a runtime-http Recipe reaches its runtime only through
    it. A proposed row, a row whose answer no longer verifies (its task is
    gone, its spec changed) and an unknown name are not here."""
    from okuro.inference.runtime_data import honoured
    from okuro.inference.runtimes import runtimes_config

    try:
        config = runtimes_config(conv)
    except Exception as exc:  # noqa: BLE001 — no config read: data rows only
        log.debug("runtime config unreadable: %s", exc)
        config = []
    try:
        data, _refused = honoured(exclude={s.name for s in config})
    except Exception as exc:  # noqa: BLE001 — no store: config only
        log.debug("runtime rows unreadable: %s", exc)
        data = []
    return {s.name: s for s in [*config, *data] if s.door_addr() is not None}


def live_recipe_engines(*, served: Optional[Callable[[], dict]] = None,
                        recipes: Optional[list[dict]] = None) -> dict[str, dict[str, dict]]:
    """module id -> {model_ref: live Recipe} — every LIVE data Recipe that can
    run here: a comfy-graph one, or a runtime-http one whose runtime is
    served (:func:`served_runtimes`; read only when such a Recipe exists).
    The engines a Module runs through the generic runner, whatever their
    family; a data-only Module can run no other. A runtime-http Recipe on a
    runtime that is not (or no longer) registered runs nothing, so it makes
    no engine."""
    try:
        from okuro.ai_models import recipes as R

        recipes = R.list_recipes(status=R.LIVE) if recipes is None else recipes
        data_runners = R.DATA_RUNNERS
    except Exception as exc:  # noqa: BLE001 — no store: no Recipe engines
        log.debug("recipes unavailable: %s", exc)
        return {}
    names: Optional[dict] = None
    out: dict[str, dict[str, dict]] = {}
    for r in recipes:
        if r.get("runner") not in data_runners:
            continue
        if r.get("runner") == "runtime-http":
            if names is None:
                names = (served or served_runtimes)()
            if str(r.get("runtime") or "") not in names:
                continue
        out.setdefault(r["module"], {})[r["model_ref"]] = r
    return out


def reonboard_engines(recipes: Optional[list[dict]] = None) -> dict[str, set[str]]:
    """module id -> models whose LIVE Recipe in it runs on a removed runner
    (:data:`okuro.ai_models.recipes.REMOVED_RUNNERS`): engines that need to
    be onboarded again (owner decision e56ad13f)."""
    try:
        from okuro.ai_models import recipes as R

        recipes = R.list_recipes(status=R.LIVE) if recipes is None else recipes
        removed = R.is_removed_runner
    except Exception as exc:  # noqa: BLE001 — no store: none
        log.debug("recipes unavailable: %s", exc)
        return {}
    out: dict[str, set[str]] = {}
    for r in recipes:
        if removed(r.get("runner")):
            out.setdefault(r["module"], set()).add(r["model_ref"])
    return out


def _recipe_engines(module_id: str) -> set[str]:
    """Models with a live data Recipe in a Module that can run here
    (:func:`live_recipe_engines`)."""
    return set(live_recipe_engines().get(module_id) or {})


def _runtime_runnable(spec, room: dict[int, GpuRoom]) -> dict:
    """Can this runtime's model start now? The card its spec names must have
    the room the spec books (``vram_gb``, the door's lease) once okuro frees
    what it governs — the same arithmetic as a bundle (:func:`_runnable`).
    A runtime without a card needs none."""
    if spec.gpu is None:
        return {"ok": True, "need_gb": None, "reason": "its runtime needs no graphics card"}
    need = round(float(spec.vram_gb), 1)
    card = room.get(int(spec.gpu))
    if card is None:
        return {"ok": False, "need_gb": need, "gpus": [],
                "reason": f"graphics card {spec.gpu} its runtime names is not usable here"}
    if card.bookable_gb:
        # the broker books a runtime above the card AT the card (gpu_peaks
        # learned_booking, K7) — never a wait that cannot end
        need = round(min(need, card.bookable_gb), 1)
    if card.room_gb >= need:
        return {"ok": True, "need_gb": need, "gpus": [card.index]}
    return {"ok": False, "need_gb": need, "gpus": [],
            "reason": (f"needs {need:.1f} GB; the most okuro can free now is "
                       f"{card.room_gb:.1f} GB on graphics card {card.index}")}


def runtime_engines(live: dict[str, dict[str, dict]], served: dict[str, Any], *,
                    room: dict[int, GpuRoom], exclude: Iterable[str] = (),
                    modules: Optional[dict[str, dict]] = None) -> list[dict]:
    """Engines served ONLY by a runtime (Onboarding v2, owner decision
    7d4d660e): a model with no bundle here whose live runtime-http Recipe
    runs on a served runtime. One row per model, in the bundle row's shape,
    ``kind: runtime``; ``modules`` = the Modules its live Recipes are in —
    the only Modules it is an engine of (it has no capability of its own to
    be listed by). Tested = its live Recipe (kept on the owner's test runs);
    Ready when the runtime's card has room now, else Waiting. ``exclude`` =
    ids a bundle already gives a row (that row stands)."""
    skip = set(exclude)
    by_model: dict[str, list[tuple[str, dict]]] = {}
    for module_id, recs in live.items():
        for model_ref, rec in recs.items():
            if rec.get("runner") == "runtime-http" and model_ref not in skip:
                by_model.setdefault(model_ref, []).append((module_id, rec))
    rows = []
    for model_ref, recs in sorted(by_model.items()):
        recs.sort(key=lambda mr: mr[0])
        name = str(recs[0][1].get("runtime") or "")
        spec = served.get(name)
        if spec is None:
            continue
        run = _runtime_runnable(spec, room)
        caps = ((modules or {}).get(recs[0][0]) or {}).get("capabilities") or ()
        rows.append({
            # its human name from the one home (model_names), never the raw id
            "id": model_ref, "kind": "runtime", "name": _humanize(model_ref),
            "capability": caps[0] if caps else None,
            "modules": [m for m, _ in recs], "runtime": name,
            "status": E_READY if run["ok"] else E_WAITING, "tested_by": "recipe",
            "tested_at": None, "error": None, "missing": [], "added_on": None,
            "added_on_basis": None, "size_gb": None, "params_b": None, "speed": None,
            "family": None, "runnable": run, "notice_seen_at": None, "trial": False,
            "own": False, "licence": None, "visible": None,
        })
    return rows


def engine_rows(bundles: list, *, room: dict[int, GpuRoom], detection: Optional[dict],
                qualifiable: Callable[[Any], bool], builtin: list[dict],
                removed: list[dict], live: dict[str, dict[str, dict]],
                served: Callable[[], dict],
                territory: Optional[Callable[[], Optional[str]]] = None,
                modules: Optional[dict[str, dict]] = None) -> list[dict]:
    """THE engine source of the ability map — every engine okuro has, in one
    list: bundles (the model registry), the built-in voice engines, models
    served only by a registered runtime (:func:`runtime_engines`), and the
    removed engines ("Can add again"). Each Module picks its engines from
    this list (:func:`_module_engines`); nothing else lists engines. The
    bench is per Module, so it is marked on each Module's own rows
    (:func:`ability_map`), never here."""
    rows = [bundle_engine(b, room=room, detection=detection, qualifiable=qualifiable,
                          territory=territory) for b in bundles]
    # Every cold start on ONE basis (from disk) before "best for X" compares
    # them — from the full stamps, whose cold_context the row does not carry.
    from okuro.inference.visible import comparable

    full = comparable([(b.qualification or {}).get("visible") for b in bundles])
    for r, v in zip(rows, full):
        if r.get("visible") and v:
            r["visible"] = {**r["visible"], "cold_start_s": v.get("cold_start_s"),
                            "cold_start_measured_s": v.get("cold_start_measured_s"),
                            "cold_start_basis": v.get("cold_start_basis")}
    rows += list(builtin)
    present = {r["id"] for r in rows}
    if any(rec.get("runner") == "runtime-http" for recs in live.values()
           for rec in recs.values()):
        rows += runtime_engines(live, served(), room=room, exclude=present, modules=modules)
    present = {r["id"] for r in rows}
    rows += [r for r in removed if r["id"] not in present]
    return rows


#: Engine statuses a live graph Recipe does not override: the hardware
#: refused it, its licence excludes here, or it was removed.
_RECIPE_KEEPS = (E_TOO_BIG, E_NOT_LICENSED, E_REMOVED)


def _module_engines(a: dict, rows: list[dict], *,
                    room_check: Optional[Callable[..., Optional[dict]]] = None,
                    live: Optional[set | Mapping[str, dict]] = None,
                    reonboard: Iterable[str] = ()) -> list[dict]:
    """Engine rows of one ability: every engine of its capabilities (a
    data-only Module, R7: only engines with a LIVE Recipe in it). An engine
    served only by a runtime (``modules`` on its row) is an engine of the
    Modules its live Recipes are in, and of no other. ``live`` = the models
    with a live data Recipe in this Module that can run here (default:
    :func:`_recipe_engines`).

    An engine with a LIVE comfy-graph Recipe in the Module counts as TESTED
    in every Module, seed ones included (Onboarding v2 P1, W1): its live
    Recipe was kept on the owner's own test runs here (or a resolved gate) —
    the test a Recipe-run engine gets. No family qualifier stands in the way
    (an unqualified bundle, family None, is such an engine; the qualifier
    tests the builder path, another job). Whether it can run NOW is still
    the card check (``room_check(engine, recipe)`` -> Ready / Waiting, or
    Too big when no card could ever hold what its run books — never a wait
    that cannot end). ``live`` as a mapping = model -> its live Recipe here,
    so the check asks what THAT Recipe's run books (:func:`recipe_need`),
    not the files' sum. An unlicensed or removed engine, or one the
    hardware's own test refused, keeps that status; a size ESTIMATE does
    not stand against a live Recipe. An engine whose live Recipe in the
    Module runs on a removed runner (``reonboard``) is
    :data:`E_NEEDS_ONBOARDING` — it runs nothing (Onboarding v2 P5)."""
    engines = [e for e in rows
               if (a["id"] in e["modules"] if e.get("modules") is not None
                   else e["capability"] in a["capabilities"])]
    live = _recipe_engines(a["id"]) if live is None else live
    reonboard = set(reonboard)
    out = []
    for e in engines:
        if not a.get("seed", True) and e["id"] not in live:
            continue
        # too big by the file-size ESTIMATE (not by the hardware's own test)
        estimated = e["status"] == E_TOO_BIG and bool((e.get("runnable") or {}).get("never"))
        if e["id"] in reonboard and e["id"] not in live and e["status"] not in _RECIPE_KEEPS:
            e = {**e, "status": E_NEEDS_ONBOARDING, "runnable": None}
        elif e["id"] in live and (e["status"] not in _RECIPE_KEEPS or estimated):
            rec = live.get(e["id"]) if isinstance(live, Mapping) else None
            if room_check is None:
                run = None
            else:
                run = room_check(e["id"], rec) if rec is not None else room_check(e["id"])
            if run is None and e["status"] in (E_READY, E_WAITING):
                # no bundle to size (a runtime-served engine): its own check stands
                out.append(e)
                continue
            ok = True if run is None else bool(run.get("ok"))
            status = (E_READY if ok else
                      E_TOO_BIG if (run or {}).get("never") else E_WAITING)
            e = {**e, "status": status, "runnable": run, "tested_by": "recipe"}
        out.append(e)
    return out


def _decide(ability: dict, engines: list[dict], *, jobs: list[dict],
            candidates: list[dict], local_ok: bool, cloud: set[str]) -> dict:
    aid = ability["id"]
    by = {s: [e for e in engines if e["status"] == s] for s in
          (E_READY, E_WAITING, E_TESTING, E_UNTESTED, E_FAILED, E_INCOMPLETE, E_TOO_BIG,
           E_REMOVED, E_NOT_LICENSED, E_NEEDS_ONBOARDING)}
    out: dict[str, Any] = {"progress": None, "stage": None, "message": None,
                           "reason": None, "size_gb": None, "time_s": None}
    my_jobs = [j for j in jobs if j.get("state") in ("running", "downloading", "queued")
               and j.get("_ability") == aid]
    if by[E_READY]:
        out["state"] = READY
    elif my_jobs or by[E_TESTING] or by[E_WAITING]:
        out["state"] = GETTING_READY
        if my_jobs:
            j = my_jobs[0]
            total = j.get("total_bytes") or 0
            out["stage"] = "downloading"
            out["progress"] = (round(min(1.0, (j.get("downloaded_bytes") or 0) / total), 3)
                               if total else None)
        elif by[E_TESTING]:
            out["stage"] = "testing"
        else:
            out["stage"] = "waiting"
            out["message"] = "Waiting for the graphics card."
    elif by[E_NEEDS_ONBOARDING] and aid not in cloud:
        # no engine runs: the one(s) it had ran a removed builder's Recipe
        out["state"] = NOT_HERE
        out["reason"] = "reonboard"
        out["message"] = NOT_HERE_TEXT["reonboard"]
    elif by[E_UNTESTED] and (local_ok or not ability["gpu"]):
        out["state"] = CAN_ADD
        out["source"] = "on_disk"
        out["size_gb"] = 0.0          # nothing to download; only a test to run
    elif by[E_REMOVED] and (local_ok or not ability["gpu"]):
        # removed engines stay listed: the ability can have them again
        out["state"] = CAN_ADD
        out["source"] = "again"
        again = min(by[E_REMOVED], key=lambda e: e.get("size_gb") or 0)
        out["size_gb"] = 0.0 if again.get("comes_back") == "linked" else again.get("size_gb")
    elif by[E_TOO_BIG]:
        # every engine okuro has for it was refused by the hardware itself
        out["state"] = NOT_HERE
        out["reason"] = "needs_stronger_gpu"
        out["message"] = NOT_HERE_TEXT["needs_stronger_gpu"]
    elif by[E_NOT_LICENSED] and not [c for c in candidates
                                     if _category_ability(c.get("category")) == aid
                                     and _candidate_testable(aid, c.get("family"))]:
        # every engine okuro has for it is under a licence that excludes here
        out["state"] = NOT_HERE
        out["reason"] = "licence_territory"
        out["message"] = NOT_HERE_TEXT["licence_territory"]
    else:
        fit = [c for c in candidates
               if _category_ability(c.get("category")) == aid
               and _candidate_testable(aid, c.get("family"))]
        if fit and local_ok:
            out["state"] = CAN_ADD
            out["source"] = "download"
            out["candidates"] = len(fit)
        else:
            out["state"] = NOT_HERE
            if aid in cloud:
                out["reason"] = "uses_cloud"
            elif ability["gpu"] and not local_ok:
                out["reason"] = "needs_stronger_gpu"
            else:
                out["reason"] = "not_yet"
            out["message"] = NOT_HERE_TEXT[out["reason"]]
    out["label"] = STATE_LABELS[out["state"]]

    # "We kept the old one" — only true when another engine IS ready.
    notice = None
    if by[E_READY]:
        unseen = [e for e in by[E_FAILED] if not e.get("notice_seen_at")]
        if unseen:
            e = max(unseen, key=lambda r: str(r.get("tested_at") or ""))
            notice = {"text": KEPT_OLD_TEXT, "engine": e["id"], "at": e.get("tested_at")}
    out["notice"] = notice
    return out


def _fastest(speeds: list[dict]) -> Optional[dict]:
    """The best measured speed among ready engines (tok/s: higher is better;
    seconds and real-time factors: lower is better)."""
    if not speeds:
        return None
    if speeds[0]["metric"] == "tokens_per_second":
        return max(speeds, key=lambda s: s["value"])
    return min(speeds, key=lambda s: s["value"])


#: Two measured speeds within this fraction of the fastest are a tie.
QUICK_TIE = 0.10


def _seconds(speed: Optional[dict]) -> Optional[float]:
    """A measured speed as "seconds of work" (lower is faster), or None.
    Only an engine's own test counts; a tiny proof render is not a speed."""
    if not speed or speed.get("basis") != "test" or not speed.get("value"):
        return None
    v = float(speed["value"])
    return 1.0 / v if speed.get("metric") == "tokens_per_second" else v


def _thumbs_bias() -> dict[str, float]:
    """engine id -> the bounded thumbs multiplier on its measured time
    (``better.thumbs_factor``, within [0.85, 1.15]). Empty when nothing is rated."""
    try:
        from okuro.ai_models.better import thumbs, thumbs_factor

        return {eid: thumbs_factor(t) for eid, t in thumbs().items()}
    except Exception as exc:  # noqa: BLE001 — no ratings readable: no bias
        log.debug("thumbs unavailable: %s", exc)
        return {}


def _quick_best(ready: list[dict], *,
                bias: Optional[dict[str, float]] = None) -> tuple[Optional[str], Optional[str]]:
    """Quick and Best for one ability.

    **Quick = the FASTEST passed engine** by its own measured speed. Speeds
    within ``QUICK_TIE`` (10 %) of the fastest are a tie, and a tie goes to
    the one the user's thumbs favour (``bias``, p6 — bounded, see
    ``better.thumbs_factor``; measured time is scaled by it before the tie is
    decided), then the smaller engine, then the id — never to a model family
    (okuro keeps no family preference, Onboarding v2 P5). Engines with no
    measured speed rank after every measured one, smallest first.

    **Best = the strongest passed engine** (largest), unchanged.
    """
    if not ready:
        return None, None
    size = sorted(ready, key=lambda e: (e.get("params_b") or e.get("size_gb") or 0, e["id"]))
    bias = bias or {}
    # The user's thumbs scale MEASURED time by at most +-15 % (bounded; only
    # engines already Ready — passed and runnable — are in this pool).
    timed = [(e, (_seconds(e.get("speed")) * bias.get(e["id"], 1.0)
                  if _seconds(e.get("speed")) is not None else None)) for e in ready]
    measured = [(e, t) for e, t in timed if t is not None]
    if measured:
        fastest = min(t for _, t in measured)
        tied = [e for e, t in measured if t <= fastest * (1 + QUICK_TIE)]
        # Within a tie the user's thumbs decide first (bias < 1 = liked);
        # unrated engines all sit at 1.0.
        quick = sorted(tied, key=lambda e: (
            bias.get(e["id"], 1.0),
            e.get("params_b") or e.get("size_gb") or 0, e["id"]))[0]["id"]
    else:
        quick = size[0]["id"]
    return quick, size[-1]["id"]


def _write_quick_best(bundles: list, ready_ids: set,
                      capability: str = "llm",
                      bias: Optional[dict[str, float]] = None) -> Optional[tuple]:
    """Write's (``llm``) or See's (``vlm``) Quick/Best by
    :mod:`okuro.ai_models.write_choice` over the engines that are Ready now —
    time to a visible (for See: correct) answer once measured. Tool-passed
    engines first; when none passed the tool check, any Ready one. None when
    the rule has no pick (the generic rule then stands)."""
    from okuro.ai_models import write_choice as W
    from okuro.bridge.local_models import _row

    rows = [_row(b) for b in bundles if b.id in ready_ids and b.capability == capability]
    for needs_tools in (True, False):
        q = W.quick(rows, needs_tools=needs_tools, capability=capability, bias=bias)
        b = W.best(rows, needs_tools=needs_tools, capability=capability)
        if q or b:
            return q or b, b or q
    return None


def _eligible(bundles: list, ready_ids: set, capability: str) -> list[str]:
    from okuro.ai_models import write_choice as W
    from okuro.bridge.local_models import _row

    try:
        rows = [_row(b) for b in bundles if b.id in ready_ids and b.capability == capability]
        return [r["id"] for r in W.ranked(rows, needs_tools=False, capability=capability)]
    except Exception as exc:  # noqa: BLE001
        log.debug("eligible engines unavailable: %s", exc)
        return sorted(ready_ids)


def _write_fallback_only(bundles: list) -> list[str]:
    """Write engines Auto reaches only as a fallback (``write_choice.dominated``)."""
    from okuro.ai_models import write_choice as W
    from okuro.bridge.local_models import _row

    try:
        rows = [_row(b) for b in bundles if b.capability == "llm"]
        return W.dominated(rows)
    except Exception as exc:  # noqa: BLE001 — a hint for clean-up, never a failure
        log.debug("fallback-only engines unavailable: %s", exc)
        return []


def _in_probe_scope(fn):
    """Run ``fn`` inside :func:`okuro.capability.probe_scope`: the map asks the
    GPU driver each question once per read, not once per layer that needs it."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        from okuro.capability import probe_scope

        with probe_scope():
            return fn(*args, **kwargs)

    return wrapper


@_in_probe_scope
def ability_map(*, root: Optional[Path] = None, bundles: Optional[list] = None,
                detection: Optional[dict] = None, room: Optional[dict] = None,
                builtin: Optional[list[dict]] = None, jobs: Optional[list[dict]] = None,
                candidates: Optional[list[dict]] = None, cloud: Optional[set] = None,
                qualifiable: Optional[Callable[[Any], bool]] = None,
                removed: Optional[list[dict]] = None,
                bias: Optional[dict[str, float]] = None,
                runtimes: Optional[dict] = None,
                benched: Optional[Mapping[str, Iterable[str]]] = None,
                run_need: Optional[Callable[[dict, str, Optional[float], dict],
                                            Optional[dict]]] = None,
                clock: Callable[[], float] = time.time) -> dict:
    """The eight abilities, their engines, and one state each.

    ``run_need(recipe, engine, floor_gb, room)`` = what a live Recipe's run
    books (default :func:`recipe_need`: the broker's rule on the Recipe's
    ComfyUI runtime, from the learned VRAM peaks).

    Every input is injectable (tests); by default it reads the live bundle
    store, the GPUs, the running downloads, the discovery list, the bridge
    config, the owner's bench (``benched``: Module id -> the engine ids
    benched for it, :func:`okuro.ai_models.model_shelf.bench_map`) and — only when a live
    runtime-http Recipe exists — the served runtimes (``runtimes``: name ->
    RuntimeSpec, :func:`served_runtimes`). Read-only — it never writes a
    stamp or starts anything.
    """
    from okuro.ai_models.bundle import scan_bundles
    from okuro.ai_models.edition import local_inference_enabled

    if detection is None:
        from okuro.capability import capabilities

        detection = capabilities()
    local_ok = bool(local_inference_enabled(detection))
    if bundles is None:
        bundles = scan_bundles(root)
    if room is None:
        try:
            room = gpu_room(detection) if local_ok else {}
        except Exception as exc:  # noqa: BLE001 — no GPU view: nothing runnable
            log.warning("gpu room unavailable: %s", exc)
            room = {}
    if qualifiable is None:
        from okuro.inference.qualifiers import is_qualifiable as qualifiable
    if builtin is None:
        builtin = builtin_engines(root)
    jobs = _pull_jobs() if jobs is None else jobs
    jobs = [{**j, "_ability": _job_ability(j)} for j in jobs
            if j.get("state") in ("running", "downloading", "queued")]
    candidates = _discovery_candidates() if candidates is None else candidates
    cloud = cloud_abilities() if cloud is None else cloud

    _terr: dict = {}

    def territory() -> Optional[str]:
        # read once per map, and only when a restricted licence asks
        if "v" not in _terr:
            from okuro.ai_models.licensing import declared_territory

            _terr["v"] = declared_territory()
        return _terr["v"]

    _served: dict = {}

    def served() -> dict:
        # read once per map, and only when a live runtime-http Recipe asks
        if "v" not in _served:
            _served["v"] = served_runtimes() if runtimes is None else dict(runtimes)
        return _served["v"]

    defs = ability_defs()
    try:
        from okuro.ai_models import recipes as R

        live_rows = R.list_recipes(status=R.LIVE)
    except Exception as exc:  # noqa: BLE001 — no store: no Recipe engines
        log.debug("recipes unavailable: %s", exc)
        live_rows = []
    live = live_recipe_engines(served=served, recipes=live_rows)
    reonboard = reonboard_engines(live_rows)
    if benched is None:
        from okuro.ai_models.model_shelf import bench_map

        benched = bench_map()
    rows = engine_rows(bundles, room=room, detection=detection, qualifiable=qualifiable,
                       builtin=builtin,
                       removed=removed_rows(root) if removed is None else removed,
                       live=live, served=served, territory=territory,
                       modules={a["id"]: a for a in defs})
    from okuro.ai_models.hidden import hidden_engine_ids, shows_hidden

    hidden: set[str] = set()
    if not shows_hidden():
        # owner decision 2026-10-20 (okuro.ai_models.hidden): an adult- or
        # roleplay-tagged engine is on no view — no chip, no pick, no estimate
        hidden = hidden_engine_ids(bundles, rows)
        if hidden:
            rows = [r for r in rows if r["id"] not in hidden]
    out = []
    bias = _thumbs_bias() if bias is None else bias
    by_id = {b.id: b for b in bundles}

    _book: dict = {}

    def plan_of(recipe: dict, engine_id: str, b) -> Optional[dict]:
        if run_need is not None:
            return run_need(recipe, engine_id, _need_gb(b), room)
        if recipe.get("runner") != "comfy-graph":
            return None
        if "v" not in _book:
            # one peak store per map, opened only when a ComfyUI Recipe asks
            try:
                from okuro.inference.gpu_peaks import PeakBook

                _book["v"] = PeakBook()
            except Exception as exc:  # noqa: BLE001 — no store: the floor, capped
                log.debug("peak store unavailable: %s", exc)
                _book["v"] = False
        return recipe_need(recipe, engine_id, _need_gb(b), room,
                           peaks=_book["v"] or _NoPeaks())

    def room_check(engine_id: str, recipe: Optional[dict] = None) -> Optional[dict]:
        b = by_id.get(engine_id)
        if b is None:
            return None
        plan = plan_of(recipe, engine_id, b) if recipe else None
        return _runnable(b, room, detection, plan=plan)

    for a in defs:
        # The bench is THIS Module's (owner decision 1c3348c3): an engine
        # benched here is still picked in every other Module it belongs to.
        off = set(benched.get(a["id"]) or ())
        engines = [{**e, "benched": e["id"] in off}
                   for e in _module_engines(a, rows, room_check=room_check,
                                            live=dict(live.get(a["id"]) or {}),
                                            reonboard=reonboard.get(a["id"]) or ())]
        decided = _decide(a, engines, jobs=jobs, candidates=candidates,
                          local_ok=local_ok, cloud=cloud)
        ready = [e for e in engines if e["status"] == E_READY]
        # The user's own engines are picked by name; Quick / Best stay okuro's
        # picks unless the user's own are all this ability has. An engine
        # BENCHED for this Module is never one of okuro's picks here (model
        # shelf M1, per Module since M1b) — it stays
        # Ready and pickable by hand; when every Ready engine is benched there
        # is no Quick / Best (Make says so, media/make.AllBenched).
        pool = [e for e in ready if not e.get("benched")]
        picks = [e for e in pool if not e.get("own")] or pool
        quick, best = _quick_best(picks, bias=bias)
        details: dict = {"engines": engines}
        if a["id"] == "write" and ready:
            # Write has its own rule (p5): measured speed, tool check, one card
            # for Quick, the quality proxy for Best — the same picks the chat
            # picker and the bridge aliases use.
            quick, best = (_write_quick_best(bundles, {e["id"] for e in picks}, bias=bias)
                           or (quick, best))
        if a["id"] == "see" and ready:
            # See follows the same rule (2026-09-28): the soonest CORRECT visible
            # answer about a picture for Quick, the strongest correct one for Best.
            quick, best = (_write_quick_best(bundles, {e["id"] for e in picks}, "vlm",
                                             bias=bias)
                           or (quick, best))
        if a["id"] in ("write", "see") and ready:
            # Engines the Write/See rule admits at all (passed, full speed,
            # answers visibly — never a thinking-only one): the only pool
            # "which is best for X" and thumbs may reorder.
            details["eligible"] = _eligible(bundles, {e["id"] for e in ready},
                                            "llm" if a["id"] == "write" else "vlm")
        if a["id"] == "write":
            # Engines chat reaches only as Auto's fallback: another engine is
            # faster AND stronger AND holds as much (D2, 2026-09-28) — the
            # first candidates for the clean-up list (p4).
            details["fallback_only"] = [e for e in _write_fallback_only(bundles)
                                        if e not in hidden]
        speeds = [e["speed"] for e in ready
                  if e.get("speed") and e["speed"].get("basis") == "test"]
        out.append({
            "id": a["id"],
            "name": a["name"],
            **decided,
            "quick": quick,
            "best": best,
            "speed": _fastest(speeds),
            "details": details,
        })
    return {
        "schema": "okuro.abilities/v1",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(clock())),
        "local": local_ok,
        "gpus": [r.to_dict() for r in (room or {}).values()],
        "abilities": out,
    }


def mark_notice_seen(engine_id: str, *, root: Optional[Path] = None,
                     clock: Callable[[], float] = time.time) -> bool:
    """Record that the "kept the old one" notice for ``engine_id`` was shown.

    Written into the engine's own test stamp (``notice_seen_at``), so it holds
    across restarts and is cleared naturally by the next test of that engine.
    """
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(clock()))
    if engine_id.startswith(("tts:", "stt:")):
        data = _builtin_stamps(root)
        if engine_id not in data:
            return False
        data[engine_id]["notice_seen_at"] = stamp
        write_builtin_stamp(engine_id, data[engine_id], root)
        return True
    from okuro.ai_models.bundle import bundles_root, load_bundle, write_bundle

    base = Path(root) if root is not None else bundles_root()
    b = load_bundle(base / engine_id)
    if b is None or not b.qualification:
        return False
    b.qualification = {**b.qualification, "notice_seen_at": stamp}
    write_bundle(b, root=base)
    return True


__all__ = ["ABILITIES", "CAN_ADD_AGAIN_TEXT", "KEPT_OLD_TEXT", "NOT_HERE_TEXT", "STATES", "STATE_LABELS",
           "GpuRoom", "ability_defs", "ability_map", "builtin_engines", "bundle_engine", "removed_rows",
           "cloud_abilities", "engine_rows", "engine_speed", "gpu_room", "live_recipe_engines",
           "reonboard_engines", "E_NEEDS_ONBOARDING",
           "mark_notice_seen", "runtime_engines", "served_runtimes", "write_builtin_stamp"]
