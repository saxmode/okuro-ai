# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: okuro edition gate — the SSOT for whether local inference is offered
#          on this deployment, and at what VRAM ceiling. air = cloud-only (no
#          GPU) → the ENTIRE local-models/inference/research surface is off;
#          advanced = GPU ≤16GB; pro = GPU >16GB. Every local-inference
#          entrypoint (discovery, engine, optimizer, suggestions, daemon task,
#          Models page) must gate on local_inference_enabled().
# index:
#   class EditionSpec / EDITIONS (the edition catalogue — one home)
#   def edition_spec
#   def edition_override
#   def hardware_edition
#   def detect_edition
#   def local_inference_enabled
#   def gpu_management_enabled  (the same gate for GPU management — owner, page)
#   def host_edition            (this host's edition, probed once per process)
#   def vram_ceiling_gb
#   def effective_detection
# AGENT_HEADER_END -->
"""Edition gate for local inference.

okuro ships in three editions, defined by the local GPU:

    air       no GPU  → cloud-only, NO local inference (whole surface off)
    advanced  ≤16 GB  → local inference, 16 GB ceiling
    pro       >16 GB  → local inference, full VRAM

The runtime signal is detected GPU VRAM (``catalog.usable_vram_gb``); an
explicit ``OKURO_EDITION`` env var overrides it when the sold plan differs from
the raw hardware. This is the single place that decision lives — surfaces call
``local_inference_enabled()`` rather than re-deriving it, so a GPU-less (air)
box never discovers, researches, serves, or suggests local models.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional

from .catalog import usable_vram_gb

AIR = "air"
ADVANCED = "advanced"
PRO = "pro"

OVERRIDE_ENV = "OKURO_EDITION"

_ADVANCED_CEILING_GB = 16.0


@dataclass(frozen=True)
class EditionSpec:
    """One edition, described as data.

    ``max_vram_gb`` is the inclusive upper bound of usable VRAM that still
    derives to this edition (None = no upper bound); the lower bound is the
    previous edition's ``max_vram_gb`` (exclusive). ``ceiling_gb`` is what
    fit-gating clamps to (None = the real GPU). The About · Tiers page reads
    this catalogue, so a new edition or a moved threshold is one edit here.
    """

    id: str
    label: str
    max_vram_gb: Optional[float]
    ceiling_gb: Optional[float]
    local_inference: bool
    summary: str


# Ascending. detect_edition walks this in order; the first edition whose
# max_vram_gb holds the usable VRAM wins.
EDITIONS: tuple[EditionSpec, ...] = (
    EditionSpec(
        id=AIR, label="Air", max_vram_gb=0.0, ceiling_gb=0.0, local_inference=False,
        summary="No GPU okuro may use. Everything AI runs through cloud providers.",
    ),
    EditionSpec(
        id=ADVANCED, label="Advanced", max_vram_gb=_ADVANCED_CEILING_GB,
        ceiling_gb=_ADVANCED_CEILING_GB, local_inference=True,
        summary="A GPU with up to 16 GB. Local models run, sized to fit 16 GB.",
    ),
    EditionSpec(
        id=PRO, label="Pro", max_vram_gb=None, ceiling_gb=None, local_inference=True,
        summary="A GPU with more than 16 GB. Local models use the whole card.",
    ),
)

_BY_ID = {e.id: e for e in EDITIONS}


def edition_spec(edition: str) -> EditionSpec:
    """The catalogue row for ``edition`` (unknown ids read as pro, matching
    vram_ceiling_gb's historic fall-through)."""
    return _BY_ID.get(edition, _BY_ID[PRO])


def edition_override() -> Optional[str]:
    """The valid ``OKURO_EDITION`` value, or None (unset or not an edition —
    an invalid value is ignored and the edition is derived)."""
    env = os.environ.get(OVERRIDE_ENV, "").strip().lower()
    return env if env in _BY_ID else None


def hardware_edition(detection: Optional[dict] = None) -> str:
    """The edition the detected hardware alone derives, ignoring the override."""
    vram = usable_vram_gb(detection or {})
    for e in EDITIONS:
        if e.max_vram_gb is None or vram <= e.max_vram_gb:
            return e.id
    return EDITIONS[-1].id


def detect_edition(detection: Optional[dict] = None) -> str:
    """Resolve the edition for this deployment.

    Precedence: explicit ``OKURO_EDITION`` (air|advanced|pro) → else derived
    from detected usable GPU VRAM (0 → air, ≤16 → advanced, else pro).
    """
    return edition_override() or hardware_edition(detection)


def local_inference_enabled(detection: Optional[dict] = None) -> bool:
    """True iff this deployment may run local models (edition != air)."""
    return edition_spec(detect_edition(detection)).local_inference


_HOST_EDITION: dict = {}


def host_edition() -> str:
    """This host's edition, the hardware probed once per process (and per
    ``OKURO_EDITION`` value) — the GPUs do not change under a running
    process, and the probe runs nvidia-smi."""
    key = os.environ.get("OKURO_EDITION", "").strip().lower()
    if key not in _HOST_EDITION:
        from okuro.capability import capabilities

        _HOST_EDITION[key] = detect_edition(capabilities())
    return _HOST_EDITION[key]


def gpu_management_enabled(detection: Optional[dict] = None) -> bool:
    """True iff this deployment manages GPUs (edition advanced or pro).

    GPU management — the GPU owner service (broker, leases, runtimes and
    their doors, the serving door, the intruder watch) and the GPU page —
    exists only where a GPU does (owner ruling 2026-10-03): ``air`` gets none
    of it. It is the SAME edition check as local inference, so one gate
    answers both; without ``detection`` it reads :func:`host_edition`.
    """
    if detection is None:
        return host_edition() != AIR
    return local_inference_enabled(detection)


def vram_ceiling_gb(edition: str) -> Optional[float]:
    """VRAM ceiling for an edition — 0 for air, 16 for advanced, None (uncapped
    beyond the actual GPU) for pro."""
    return edition_spec(edition).ceiling_gb


def effective_detection(detection: Optional[dict] = None) -> dict:
    """Detection with each GPU's VRAM clamped to the edition ceiling.

    Fit-gating (catalog.rank / acquire) uses this so an explicit
    OKURO_EDITION=advanced on a physically larger box still caps model choice
    at 16 GB. Without an override it is a no-op (advanced hardware is already
    ≤16 GB). air returns no usable GPU, so nothing fits.
    """
    detection = detection or {}
    cap = vram_ceiling_gb(detect_edition(detection))
    if cap is None:
        return detection
    gpus = []
    for g in detection.get("gpus", []):
        g2 = dict(g)
        g2["vram_gb"] = min(float(g.get("vram_gb", 0) or 0), cap)
        gpus.append(g2)
    return {**detection, "gpus": gpus}
