# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: model_for(capability) — the ONE rule that decides which level of a
#          local capability (dictation, embeddings) a host runs. The level
#          follows the edition (ai_models.edition); hardware refines it only
#          inside the edition, through capability.recommended_device. No other
#          module ranks hardware into a tier.
# index:
#   class Level / LADDERS (each capability's levels, ascending)
#   class ModelChoice
#   def levels / level / rank
#   def device_for
#   def model_for
# AGENT_HEADER_END -->
"""One VRAM-gated axis for every local capability.

The edition (air / advanced / pro) is okuro's only tier. A capability does not
keep a ladder of its own; it lists its LEVELS and says, per level, which
edition first offers it and whether it needs a GPU. ``model_for`` picks the
highest level the host's edition offers:

* ``min_edition`` — the lowest edition that offers the level.
* ``needs_gpu`` — the level also needs a GPU an always-on model may live on.
  That is ``capability.recommended_device``'s call (never the display GPU,
  enough VRAM). It is the only hardware refinement inside an edition, so an
  advanced box whose card cannot host the model stays on the level below.

Which concrete model a level loads (Whisper size, embedding checkpoint) stays
with the capability (``voice.tier.TIERS``, ``embed.config.TIERS``) — that is a
catalogue, not a rule. Explicit overrides (``OKURO_STT_TIER``,
``OKURO_EMBED_DISABLED``, ``OKURO_TTS_ENGINE``) are applied by their owners on
top of this pick. Read-aloud voice already follows the edition through each
engine's ``auto_editions`` (``peer.delivery.tts``).

Device on ``air``: the edition says no GPU okuro may use, so a CUDA device is
never handed out there — even when ``OKURO_EDITION=air`` runs on a GPU box.
Apple ``mps`` is not a GPU the edition can see (detection counts NVIDIA VRAM),
so it stays available on air as before.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from . import edition as ED

DICTATION = "dictation"
EMBEDDINGS = "embeddings"


@dataclass(frozen=True)
class Level:
    """One level of a capability, as data."""

    id: str
    label: str
    min_edition: str
    needs_gpu: bool


# Ascending. A capability's level ids are its own persisted vocabulary
# (stt-config.yaml, embed-config.yaml); the labels are what users read.
LADDERS: dict[str, tuple[Level, ...]] = {
    DICTATION: (
        Level("light", "Light", ED.AIR, needs_gpu=False),
        Level("standard", "Standard", ED.AIR, needs_gpu=False),
        Level("best", "Best", ED.ADVANCED, needs_gpu=True),
    ),
    EMBEDDINGS: (
        Level("low", "Standard", ED.AIR, needs_gpu=False),
        Level("high", "Best", ED.ADVANCED, needs_gpu=True),
    ),
}

_EDITION_RANK = {e.id: i for i, e in enumerate(ED.EDITIONS)}


@dataclass(frozen=True)
class ModelChoice:
    """What ``model_for`` decided for one capability on one host."""

    capability: str
    level: str
    label: str
    # Where an always-on model may run on this host ("cpu" | "cuda:N" | "mps");
    # a CPU-only level (voice "light") ignores it.
    device: str
    edition: str
    # Why the level is not the capability's top one ("" when it is).
    held_by: str = ""


def levels(capability: str) -> tuple[Level, ...]:
    return LADDERS[capability]


def level(capability: str, level_id: str) -> Level:
    for lv in LADDERS[capability]:
        if lv.id == level_id:
            return lv
    raise KeyError(f"{capability} has no level {level_id!r}")


def rank(capability: str, level_id: str) -> int:
    return [lv.id for lv in LADDERS[capability]].index(level_id)


def device_for(detection: dict, edition: str) -> str:
    """Where an always-on local model runs: the shared device rule, never a
    CUDA device on an edition without local inference."""
    from okuro.capability import recommended_device

    dev = recommended_device(detection)
    if dev.startswith("cuda:") and not ED.edition_spec(edition).local_inference:
        return "cpu"
    return dev if dev != "auto" else "cpu"


def model_for(capability: str, detection: Optional[dict] = None,
              edition: Optional[str] = None) -> ModelChoice:
    """The level ``capability`` runs at on this host.

    ``edition`` defaults to :func:`edition.detect_edition` (so ``OKURO_EDITION``
    counts); About · Tiers passes it explicitly to ask "what would edition X
    do on this hardware" without the override leaking in.
    """
    if detection is None:
        from okuro.capability import capabilities

        detection = capabilities()
    ed = edition or ED.detect_edition(detection)
    device = device_for(detection, ed)
    on_gpu = device.startswith("cuda:")
    ladder = LADDERS[capability]
    picked, held_by = ladder[0], ""
    for lv in ladder:
        if _EDITION_RANK.get(lv.min_edition, 0) > _EDITION_RANK.get(ed, len(_EDITION_RANK)):
            held_by = held_by or "edition"
            continue
        if lv.needs_gpu and not on_gpu:
            held_by = held_by or "no GPU for an always-on model"
            continue
        picked = lv
    if picked is ladder[-1]:
        held_by = ""
    return ModelChoice(capability=capability, level=picked.id, label=picked.label,
                       device=device, edition=ed, held_by=held_by)
