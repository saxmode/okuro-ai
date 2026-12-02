# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: About · Tiers — one read-only overview of okuro's tiers for the web
#          UI: which edition this host is on and why, every edition side by
#          side, and what each capability does per edition. Every cell is
#          COMPUTED by calling the gate that decides it (edition catalogue,
#          TTS engine registry, key catalogue, model_for for dictation and
#          embeddings) — nothing here re-states a threshold. Repo retrieval
#          depth is the one row chosen per repo rather than by the edition.
# index:
#   def overview
#   def _current / _edition_rows / _capabilities / _level_row / _overrides
#   def _sample_detection (a synthetic host at a given VRAM)
# AGENT_HEADER_END -->
"""Tier overview for About · Tiers.

The edition (air / advanced / pro, ``ai_models.edition``) is okuro's one
tier. Local inference follows it directly; dictation and embeddings follow it
through ``ai_models.model_for``. Repo retrieval depth is chosen per repo and is
not a tier. Rows carry ``axis`` = ``edition`` or ``per_repo`` and ``source`` =
the function that decides them.

Per-edition cells for dictation and embeddings are found by asking
``model_for`` what it picks for that edition on synthetic hosts across the
edition's VRAM range (``_sample_detection``) — where the hardware refines the
pick inside an edition, the switch point comes from the rule, not from here.
"""

from __future__ import annotations

import os
from typing import Any, Callable, Optional

from . import edition as ED

ON, OFF, LIMITED, VARIES = "on", "off", "limited", "varies"

# Synthetic VRAM probes per edition: its lower and upper end. Pro has no upper
# bound, so its probes are just above the advanced ceiling and a large card.
_PRO_PROBE_HIGH_GB = 48.0
_PROBE_FLOOR_GB = 1.0
# Resolution at which a level's switch point inside an edition is found.
_STEP_GB = 0.5


def _probe_points(spec: ED.EditionSpec, prev_max: Optional[float]) -> list[float]:
    if not spec.local_inference:
        return [0.0]
    low = (prev_max or 0.0) + _PROBE_FLOOR_GB
    high = spec.max_vram_gb if spec.max_vram_gb is not None else _PRO_PROBE_HIGH_GB
    return [low, high]


def _first_visible_index() -> int:
    """A GPU index this process can address, so recommended_device (which maps
    global → local ordinals through CUDA_VISIBLE_DEVICES) accepts the sample."""
    cvd = (os.environ.get("CUDA_VISIBLE_DEVICES") or "").split(",")[0].strip()
    return int(cvd) if cvd.isdigit() else 0


def _sample_detection(vram_gb: float) -> dict:
    """A host with one non-display GPU of ``vram_gb`` (no GPU when 0)."""
    if vram_gb <= 0:
        return {"gpus": []}
    return {"gpus": [{"index": _first_visible_index(), "name": "sample",
                      "vram_gb": vram_gb, "is_display": False, "servable": True,
                      "reserve_gb": 0.0}]}


def _probes() -> list[tuple[ED.EditionSpec, list[float]]]:
    out, prev = [], None
    for spec in ED.EDITIONS:
        out.append((spec, _probe_points(spec, prev)))
        prev = spec.max_vram_gb
    return out


def _edition_gate_row(row_id: str, label: str, note_on: Callable[[ED.EditionSpec], str],
                      source: str) -> dict:
    """A capability that is on exactly where the edition allows local inference."""
    cells = {}
    for spec in ED.EDITIONS:
        if spec.local_inference:
            state = LIMITED if spec.ceiling_gb else ON
            cells[spec.id] = {"state": state, "note": note_on(spec)}
        else:
            cells[spec.id] = {"state": OFF, "note": "Needs a local GPU"}
    return {"id": row_id, "label": label, "axis": "edition", "source": source, "cells": cells}


def _ceiling_note(spec: ED.EditionSpec) -> str:
    return (f"Models up to {spec.ceiling_gb:g} GB" if spec.ceiling_gb
            else "Uses the whole GPU")


def _tts_row() -> dict:
    from okuro.peer.delivery import tts

    engines = [tts.engine_spec(n) for n in tts.registered_engines()]
    floor = next((e for e in engines if e and e.floor), None)
    cells = {}
    for spec in ED.EDITIONS:
        picks = sorted((e for e in engines if e and not e.floor and spec.id in e.auto_editions),
                       key=lambda e: e.auto_priority, reverse=True)
        names = [e.name.capitalize() for e in picks]
        floor_name = (floor.name if floor else tts.FLOOR_ENGINE).capitalize()
        if names:
            note = f"{', '.join(names)} when installed, else {floor_name}"
            cells[spec.id] = {"state": ON, "note": note, "engines": names + [floor_name]}
        else:
            cells[spec.id] = {"state": LIMITED, "note": f"{floor_name} (CPU voice)",
                              "engines": [floor_name]}
    return {"id": "tts", "label": "Read-aloud voice (podcast, briefs)", "axis": "edition",
            "source": "okuro.peer.delivery.tts::active_engine", "cells": cells}


def _keys_row() -> dict:
    from okuro.keys import catalog as K

    pool = K.get_catalog().visible()
    every = {e.id for e in pool if e.editions is None}
    cells = {}
    for spec in ED.EDITIONS:
        rel = K.relevant_entries(spec.id, has_cli=lambda _n: True, entries=pool)
        gated = [e.label for e in rel if e.id not in every]
        cells[spec.id] = {
            "state": ON if gated else LIMITED,
            "note": (f"+ {', '.join(gated)}" if gated else "Cloud provider keys only"),
            "count": len(rel),
        }
    return {"id": "keys", "label": "API keys offered in Settings", "axis": "edition",
            "source": "okuro.keys.catalog::relevant_entries", "cells": cells}


def _level_row(row_id: str, label: str, capability: str,
               describe: Callable[[str], str]) -> dict:
    """A model_for capability: ask the rule, per edition, across its VRAM range."""
    from . import model_for as MF

    ladder = [lv.id for lv in MF.levels(capability)]
    cells = {}
    for spec, points in _probes():
        picked, steps = [], []
        v, high = points[0], points[-1]
        while True:  # walk the edition's VRAM range; record where the pick changes
            t = MF.model_for(capability, _sample_detection(v), edition=spec.id).level
            if t not in picked:
                picked.append(t)
                steps.append(v)
            if v >= high:
                break
            v = min(high, v + _STEP_GB)
        if len(picked) > 1:
            note = describe(picked[0]) + "".join(
                f"; {describe(t)} from {at:g} GB" for t, at in zip(picked[1:], steps[1:]))
            cells[spec.id] = {"state": VARIES, "values": picked, "from_gb": steps, "note": note}
        else:
            state = ON if picked[0] == ladder[-1] else LIMITED
            cells[spec.id] = {"state": state, "values": picked, "note": describe(picked[0])}
    return {"id": row_id, "label": label, "axis": "edition",
            "source": "okuro.ai_models.model_for::model_for", "ladder": ladder, "cells": cells}


def _stt_row() -> dict:
    from okuro.voice import tier as V

    from .model_for import DICTATION

    def describe(t: str) -> str:
        s = V.TIERS[t]
        return f"{s.label} (Whisper {s.stream_model})"

    return _level_row("stt", "Dictation (speech to text)", DICTATION, describe)


def _embed_row() -> dict:
    from okuro.embed import config as EC

    from .model_for import EMBEDDINGS, level

    def describe(t: str) -> str:
        return f"{level(EMBEDDINGS, t).label} ({EC.TIERS[t].model_id.split('/')[-1]})"

    return _level_row("embed", "Semantic search embeddings", EMBEDDINGS, describe)


def _repo_row() -> dict:
    from okuro.cortex.tier_policy import DEPTHS

    cells = {spec.id: {"state": ON, "note": f"Chosen per repo: {' · '.join(DEPTHS)}"}
             for spec in ED.EDITIONS}
    return {"id": "repo_depth", "label": "Code retrieval depth (managed repos)",
            "axis": "per_repo", "source": "okuro.cortex.tier_policy::should_embed",
            "cells": cells}


def _capabilities() -> list[dict]:
    always = {"id": "cloud", "label": "Cloud chat, agents, memory, code search",
              "axis": "edition", "source": "not gated by edition",
              "cells": {s.id: {"state": ON, "note": "Through your cloud providers"}
                        for s in ED.EDITIONS}}
    rows = [
        always,
        _edition_gate_row("local_llm", "Local language models", _ceiling_note,
                          "okuro.inference.engine::EngineRunner.start"),
        _edition_gate_row("local_media", "Local image, video, music and 3D",
                          lambda s: "Through ComfyUI on your GPU",
                          "okuro.inference.comfy::ComfyAdapter._edition_gate"),
        _edition_gate_row("models", "Find, download and suggest models",
                          lambda s: (f"Ranked to fit {s.ceiling_gb:g} GB" if s.ceiling_gb
                                     else "Ranked to fit your GPU"),
                          "okuro.web.app::api_models_pull"),
        _edition_gate_row("gpu", "GPU management — leases, runtimes, serving",
                          lambda s: "GPU page, engine start, activation",
                          "okuro.inference.activation::run_pending_activations"),
    ]
    for build in (_tts_row, _keys_row, _stt_row, _embed_row):
        try:
            rows.append(build())
        except Exception as exc:  # noqa: BLE001 — one row failing must not blank the page
            rid = build.__name__.strip("_").removesuffix("_row")
            rows.append({"id": rid, "label": rid, "axis": "edition",
                         "source": "unavailable", "error": str(exc), "cells": {}})
    rows.append(_repo_row())
    return rows


def _edition_rows(current: str) -> list[dict]:
    rows, prev = [], None
    for spec in ED.EDITIONS:
        if not spec.local_inference:
            hardware = "No usable GPU"
        elif spec.max_vram_gb is None:
            hardware = f"GPU with more than {prev:g} GB"
        else:
            hardware = f"GPU with up to {spec.max_vram_gb:g} GB"
        rows.append({"id": spec.id, "label": spec.label, "summary": spec.summary,
                     "hardware": hardware, "min_vram_gb_exclusive": prev,
                     "max_vram_gb": spec.max_vram_gb, "ceiling_gb": spec.ceiling_gb,
                     "local_inference": spec.local_inference,
                     "current": spec.id == current})
        prev = spec.max_vram_gb
    return rows


def _current(detection: dict) -> dict:
    from okuro.capability import _DISPLAY_SERVABLE_MIN_GB, is_servable

    from .catalog import usable_vram_gb

    override = ED.edition_override()
    hw = ED.hardware_edition(detection)
    effective = override or hw
    gpus, best = [], None
    for g in detection.get("gpus", []):
        servable = is_servable(g)
        usable = (float(g.get("vram_gb", 0) or 0) - float(g.get("reserve_gb", 0) or 0)
                  if servable else 0.0)
        row = {"index": g.get("index"), "name": g.get("name"),
               "vram_gb": g.get("vram_gb"), "is_display": bool(g.get("is_display")),
               "servable": servable, "reserve_gb": g.get("reserve_gb", 0.0),
               "usable_gb": round(usable, 1), "decides": False}
        gpus.append(row)
        if servable and (best is None or usable > best["usable_gb"]):
            best = row
    if best is not None and best["usable_gb"] > 0:
        best["decides"] = True
    spec = ED.edition_spec(effective)
    return {
        "edition": effective, "label": spec.label,
        "source": "override" if override else "hardware",
        "hardware_edition": hw, "override": override,
        "override_env": ED.OVERRIDE_ENV,
        "usable_vram_gb": round(usable_vram_gb(detection), 1),
        "vram_ceiling_gb": spec.ceiling_gb,
        "local_inference": spec.local_inference,
        "display_servable_min_gb": _DISPLAY_SERVABLE_MIN_GB,
        "gpus": gpus,
    }


def _axis_current(detection: dict) -> dict:
    """What dictation, embeddings and the voice resolve to on THIS host now."""
    from . import model_for as MF

    out: dict[str, Any] = {}
    try:
        from okuro.voice import tier as V

        t, reason = V.resolve_tier(detection)
        out["stt"] = {"value": t, "label": V.TIERS[t].label, "reason": reason,
                      "entitled": V.entitled_tier(), "edition_pick": V.edition_tier(detection)}
    except Exception as exc:  # noqa: BLE001
        out["stt"] = {"error": str(exc)}
    try:
        from okuro.embed import config as EC

        pick = MF.model_for(MF.EMBEDDINGS, detection).level
        cfg = EC.load()
        value = cfg.tier if cfg else pick
        if not cfg:
            reason = "auto"
        elif value == pick:
            reason = f"saved ({cfg.chosen_by})"
        else:
            # The saved model is kept: switching it re-embeds every index
            # (one embedding space per corpus), so it is never changed behind
            # the user's back — the page shows the gap instead.
            reason = (f"saved ({cfg.chosen_by}); the edition picks "
                      f"{MF.level(MF.EMBEDDINGS, pick).label}")
        out["embed"] = {"value": value, "label": MF.level(MF.EMBEDDINGS, value).label,
                        "reason": reason, "edition_pick": pick}
    except Exception as exc:  # noqa: BLE001
        out["embed"] = {"error": str(exc)}
    try:
        from okuro.peer.delivery.tts import active_engine

        out["tts"] = {"value": active_engine()}
    except Exception as exc:  # noqa: BLE001
        out["tts"] = {"error": str(exc)}
    return out


def _overrides() -> list[dict]:
    """The switches that change a tier, and what each one moves."""
    from okuro.cortex.tier_policy import EMBED_DISABLED_ENV

    spec = [
        (ED.OVERRIDE_ENV, "edition", "Sets the edition when your plan differs from the hardware. "
                                     "Everything above follows it, dictation and embeddings "
                                     "included; advanced on a bigger card still caps models at "
                                     "the ceiling."),
        ("OKURO_ENTITLEMENT", "dictation", "Stub: caps the dictation level (light · standard · "
                                           "best). No billing exists; unset allows every level."),
        ("OKURO_STT_TIER", "dictation", "Forces a dictation level for testing, even above "
                                        "what the edition gives."),
        ("OKURO_TTS_ENGINE", "read-aloud voice", "Pins a voice engine instead of the edition pick."),
        (EMBED_DISABLED_ENV, "embeddings", "Turns neural embeddings off everywhere (search falls back "
                                           "to keyword)."),
    ]
    return [{"env": env, "moves": moves, "effect": effect,
             "value": (os.environ.get(env) or None)} for env, moves, effect in spec]


def overview(detection: Optional[dict] = None) -> dict:
    """Everything About · Tiers shows. Read-only; probes the GPUs once."""
    if detection is None:
        from okuro.capability import capabilities

        detection = capabilities()
    current = _current(detection)
    return {
        "current": current,
        "editions": _edition_rows(current["edition"]),
        "capabilities": _capabilities(),
        "axes_current": _axis_current(detection),
        "overrides": _overrides(),
        "entitlement": {
            "billing": False,
            "note": "The edition is a hardware fact today. It follows the GPU unless "
                    f"{ED.OVERRIDE_ENV} is set; no subscription check exists yet.",
        },
    }
