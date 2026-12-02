# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: THE mode registry — one enum of input→output modes that models,
#          Modules and discoveries all reference. Each id names its inputs,
#          its output, its variant and the source vocabulary it comes from
#          (HF pipeline_tag, HF free tag, ComfyUI template tag, Civitai
#          baseModel, synonym). Pure data, no I/O.
# index:
#   media vocabulary (INPUT_TYPES / OUTPUT_TYPES)
#   class Mode
#   MODES                     (the registry, ordered)
#   HF_TASK_TAGS              (pipeline_tag AND task-shaped free tags → mode ids)
#   HF_SYNONYMS               (free-text tags HF has no task for → mode ids)
#   COMFY_TEMPLATE_TAGS       (ComfyUI templates index `tags` → mode ids)
#   SUBJECT_SYNONYMS | ANALYSIS_PIPELINES | ANALYSIS_TAG_WORDS | BACKBONE_TAGS
#                             (D2d: "is about X" vs "produces X")
#   def get | def mode_ids | def variants (what a Module does) | VARIANT_NODES | def node_word
#   (the node it is, Studio) | def modality_of | def makes_media | def refined
# AGENT_HEADER_END -->
"""One mode enum (Discovery v2, package D2).

A **mode** is a typed transformation: ``inputs[] → output``, with a ``variant``
where one input→output pair has several distinct jobs (text→audio is music,
song, sound effects or speech). It is NOT a Module name. Module names (Draw,
Film, Listen …) are product words and live with the Module contract; this
registry only says what a model can turn into what (critique C2: the two
vocabularies must not be mixed).

Every id lists the source vocabulary it is derived from, so an id can always
be traced back to the words a publisher actually wrote:

* ``hf-pipeline:<tag>`` — HuggingFace ``pipeline_tag`` (huggingface.js
  ``pipelines.ts``), single-valued per repo
* ``hf-tag:<tag>``      — a task-shaped HF free tag (``text-to-audio-video`` …),
  multi-valued; LTX-2.5 lists eleven
* ``synonym:<tag>``     — a free tag HF has no task for (``lipsync``,
  ``voice-cloning``, ``s2v``, ``sound-effects`` …); the long tail measured in
  research 37c556ab §2b
* ``comfy-tag:<tag>``   — ComfyUI ``workflow_templates`` index ``tags``
* ``civitai:<pattern>`` — Civitai ``baseModel`` / ``type`` (see
  :mod:`okuro.ai_models.mode_classifier`)

``refines`` names the generic ids a specific id replaces when both are claimed
for the same model: Wan2.2-S2V-14B carries ``pipeline_tag=image-to-video`` and
the free tag ``s2v``; it is an avatar model, so ``s2v-avatar`` refines ``i2v``
and the plain i2v claim is dropped.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Optional

#: What a mode can consume. ``mask`` is a region (inpaint); ``3d`` a mesh.
INPUT_TYPES = ("text", "image", "audio", "video", "mask", "3d")

#: What a mode can produce. ``audio+video`` is one synchronised clip (LTX-2.x,
#: MiniMax-H3) — not two outputs. ``depth`` and ``mask`` are control maps.
OUTPUT_TYPES = ("text", "image", "audio", "video", "audio+video", "3d",
                "embedding", "mask", "depth")

#: DERIVED PICTURES: outputs that are a picture of something about the input
#: (how far, which way a surface faces, where the subject is). Stored, shown
#: and chained exactly as a picture (an image asset tagged with its kind), so
#: a depth map can be the picture a later mode starts from. ``normal`` has no
#: mode of its own today: it comes as a second output of a depth model
#: (MoGe renders depth, normal and mask from one inference).
PICTURE_OUTPUTS = ("depth", "normal", "mask")

#: The legacy output buckets (`model_discoveries.modality`) — kept so a mode
#: can answer the question the old schema asked without a second table.
LEGACY_MODALITIES = ("text", "image", "video", "audio", "vision", "3d", "embedding")


@dataclass(frozen=True)
class Mode:
    """One input→output mode."""

    id: str
    inputs: tuple[str, ...]
    output: str
    variant: str
    label: str
    modality: str                  # legacy bucket, see LEGACY_MODALITIES
    sources: tuple[str, ...]       # vocabulary this id is derived from
    refines: tuple[str, ...] = ()  # generic ids this one supersedes

    def to_dict(self) -> dict:
        return {
            "id": self.id, "inputs": list(self.inputs), "output": self.output,
            "variant": self.variant, "label": self.label,
            "modality": self.modality, "sources": list(self.sources),
            "refines": list(self.refines),
        }


def _m(id, inputs, output, variant, label, modality, sources, refines=()):
    return Mode(id, tuple(inputs), output, variant, label, modality,
                tuple(sources), tuple(refines))


# ORDER IS MEANINGFUL: it is the order modes are reported in, generation
# before editing before analysis, so a list of a model's modes reads the same
# way every time.
_REGISTRY: tuple[Mode, ...] = (
    # --- image -------------------------------------------------------------
    _m("t2i", ["text"], "image", "generic", "text → picture", "image",
       ["hf-pipeline:text-to-image", "comfy-tag:Text to Image"]),
    _m("i2i", ["image", "text"], "image", "generic", "picture → picture", "image",
       ["hf-pipeline:image-to-image"]),
    _m("i2i-edit", ["image", "text"], "image", "edit", "edit a picture by instruction",
       "image",
       ["hf-pipeline:image-text-to-image", "comfy-tag:Image Edit",
        "synonym:image-editing", "synonym:image-edit", "synonym:instruct-edit",
        "civitai:kontext|edit"],
       refines=["i2i"]),
    _m("inpaint", ["image", "mask", "text"], "image", "inpaint",
       "repaint a region of a picture", "image",
       ["comfy-tag:Inpainting", "comfy-tag:Outpainting", "synonym:inpainting",
        "synonym:outpainting"],
       refines=["i2i"]),
    _m("upscale", ["image"], "image", "upscale", "picture → sharper, larger picture",
       "image",
       ["comfy-tag:Image Upscale", "synonym:upscale", "synonym:upscaler",
        "synonym:super-resolution", "synonym:upscaling", "civitai-type:Upscaler"],
       refines=["i2i"]),
    # HF's image-segmentation / mask-generation tasks cover scene labelling,
    # body and face parts, documents, medical scans and point-to-segment
    # (huggingface.co/tasks): a picture's regions as masks, ``segment``. Only
    # the words of the background-removal JOB make the narrower ``cutout``
    # (measured 2026-10-25: 57 of 70 rows the pipeline tag alone filed as
    # "cut the subject out" were scene, part or prompted segmenters).
    _m("cutout", ["image"], "mask", "cutout", "cut the subject out of a picture",
       "image",
       ["comfy-tag:Remove Background", "synonym:background-removal",
        "synonym:remove-background", "synonym:matting", "synonym:image-matting",
        "synonym:portrait-matting", "synonym:salient-object-detection"],
       refines=["segment"]),
    _m("segment", ["image"], "mask", "segment", "picture → its regions as masks",
       "image",
       ["hf-pipeline:image-segmentation", "hf-pipeline:mask-generation"]),
    _m("depth", ["image"], "depth", "depth", "picture → depth map", "image",
       ["hf-pipeline:depth-estimation", "comfy-tag:Depth Estimation",
        "comfy-tag:Depth"]),
    # --- video -------------------------------------------------------------
    _m("t2v", ["text"], "video", "generic", "text → video", "video",
       ["hf-pipeline:text-to-video", "comfy-tag:Text to Video", "civitai:t2v",
        "synonym:ti2v"]),
    _m("i2v", ["image", "text"], "video", "generic", "picture → video", "video",
       ["hf-pipeline:image-to-video", "hf-pipeline:image-text-to-video",
        "comfy-tag:Image to Video", "civitai:i2v", "synonym:ti2v"]),
    _m("flf2v", ["image", "text"], "video", "first-last-frame",
       "first + last picture → video", "video",
       ["comfy-tag:FLF2V", "synonym:flf2v", "synonym:first-last-frame"]),
    # CHAR-VID (2026-11-19): reference pictures (a person, an outfit, a place)
    # that the clip keeps, beside an optional start picture. Vocabulary read
    # 2026-11-19: the ComfyUI templates index tags video_minimax_h3_r2v and
    # api_minimax_h3_r2v "Reference to Video"; HF free tags reference-to-video,
    # r2v, ref2v (MiniMax-H3 derivatives) and subject-to-video (Phantom-Wan
    # builds) each return repos. Not a refinement of i2v: a model that keeps
    # references still starts from one picture as well.
    _m("r2v", ["image", "text"], "video", "reference",
       "reference pictures → video", "video",
       ["comfy-tag:Reference to Video", "synonym:reference-to-video", "synonym:r2v",
        "synonym:ref2v", "synonym:subject-to-video"]),
    _m("v2v", ["video", "text"], "video", "generic", "video → video", "video",
       ["hf-pipeline:video-to-video", "comfy-tag:Video to Video",
        "comfy-tag:Video Edit", "synonym:video-editing"]),
    _m("video-upscale", ["video"], "video", "upscale", "video → sharper, larger video",
       "video",
       ["comfy-tag:Video Upscale", "synonym:video-upscale",
        "synonym:video-super-resolution"],
       refines=["v2v"]),
    _m("a2v", ["audio", "text"], "video", "generic", "sound → video", "video",
       ["hf-tag:audio-to-video", "comfy-tag:Audio to Video"]),
    _m("s2v-avatar", ["image", "audio", "text"], "video", "avatar",
       "picture + speech → talking video", "video",
       ["synonym:s2v", "synonym:speech-to-video", "synonym:talking-head",
        "comfy-tag:Audio to Video (io image+audio)", "civitai:s2v"],
       refines=["i2v", "a2v", "i2i"]),
    _m("lipsync", ["video", "audio"], "video", "lipsync",
       "video + speech → lips in sync", "video",
       ["synonym:lipsync", "synonym:lip-sync", "synonym:lip-synchronization",
        "comfy-tag:Lip Sync"],
       refines=["v2v", "i2i"]),
    _m("t2a-video", ["text"], "audio+video", "generic",
       "text → video with sound", "video",
       ["hf-tag:text-to-audio-video"]),
    _m("i2a-video", ["image", "text"], "audio+video", "generic",
       "picture → video with sound", "video",
       ["hf-tag:image-to-audio-video", "hf-tag:image-text-to-audio-video"]),
    # --- audio -------------------------------------------------------------
    _m("v2a", ["video", "text"], "audio", "foley", "video → matching sound", "audio",
       ["hf-tag:video-to-audio", "synonym:video-to-audio", "synonym:v2a"]),
    _m("t2a", ["text"], "audio", "generic", "text → sound", "audio",
       ["hf-pipeline:text-to-audio", "comfy-tag:Text to Audio",
        "synonym:audio-generation"]),
    _m("t2m-music", ["text"], "audio", "music", "text → music", "audio",
       ["comfy-tag:Text to Music", "comfy-tag:Music", "synonym:music",
        "synonym:music-generation", "synonym:text-to-music", "synonym:text2music",
        "civitai:ace audio|stable audio"],
       refines=["t2a"]),
    _m("song", ["text"], "audio", "song", "lyrics → sung song", "audio",
       ["synonym:song-generation", "synonym:lyrics-to-song", "synonym:singing",
        "synonym:song"],
       refines=["t2a", "t2m-music"]),
    _m("sfx", ["text"], "audio", "sfx", "text → sound effect", "audio",
       ["synonym:sound-effects", "synonym:sound-effect", "synonym:sfx",
        "synonym:foley"],
       refines=["t2a"]),
    _m("tts", ["text"], "audio", "speech", "text → speech", "audio",
       ["hf-pipeline:text-to-speech", "hf-tag:tts", "comfy-tag:Text to Speech",
        "comfy-tag:TTS"]),
    _m("voice-clone", ["text", "audio"], "audio", "clone",
       "text + voice sample → speech in that voice", "audio",
       ["synonym:voice-cloning", "synonym:voice-clone", "synonym:zero-shot-tts",
        "comfy-tag:Voice Cloning"]),
    _m("a2a", ["audio"], "audio", "generic", "sound → sound", "audio",
       ["hf-pipeline:audio-to-audio", "comfy-tag:Audio Editing"]),
    _m("s2s", ["audio"], "audio", "speech", "speech → speech in another voice", "audio",
       ["synonym:voice-conversion", "synonym:speech-to-speech", "synonym:rvc",
        "synonym:svc", "synonym:singing-voice-conversion"],
       refines=["a2a"]),
    _m("stt", ["audio"], "text", "transcribe", "speech → text", "audio",
       ["hf-pipeline:automatic-speech-recognition", "comfy-tag:Speech to Text"]),
    # --- 3d ----------------------------------------------------------------
    _m("i23d", ["image"], "3d", "generic", "picture → 3D model", "3d",
       ["hf-pipeline:image-to-3d", "comfy-tag:Image to 3D", "civitai:hunyuan 3d|trellis"]),
    _m("t23d", ["text"], "3d", "generic", "text → 3D model", "3d",
       ["hf-pipeline:text-to-3d", "comfy-tag:Text to 3D"]),
    # --- understanding / text ---------------------------------------------
    _m("vlm", ["image", "text"], "text", "understand", "picture/video → answer", "vision",
       ["hf-pipeline:image-text-to-text", "hf-pipeline:image-to-text",
        "hf-pipeline:visual-question-answering", "hf-pipeline:video-text-to-text"]),
    _m("text", ["text"], "text", "chat", "text → text", "text",
       ["hf-pipeline:text-generation", "hf-pipeline:text2text-generation",
        "comfy-tag:Text Generation", "comfy-tag:LLM", "gguf-arch:<llm>"]),
    _m("embed", ["text"], "embedding", "embedding", "text → vector", "embedding",
       ["hf-pipeline:feature-extraction", "hf-pipeline:sentence-similarity",
        "gguf-arch:bert|nomic-bert"]),
)

MODES: dict[str, Mode] = {m.id: m for m in _REGISTRY}

# --- what a model DOES vs what it is ABOUT (D2d) --------------------------------
#
# A tag can name the job ("text-to-speech") or only the subject a model deals
# with ("music"). A song DETECTOR is tagged ``song`` exactly like a song
# generator; only its task tells them apart. The classifier
# (:mod:`mode_classifier`) reads these three tables to keep "mentions /
# detects / is about X" from becoming "produces X".

#: Synonyms that name a SUBJECT (a medium or genre), not a transformation.
#: They count as a producing mode only for a model whose own task is not
#: analysis (see ANALYSIS_PIPELINES / ANALYSIS_TAG_WORDS).
SUBJECT_SYNONYMS: frozenset[str] = frozenset({
    "music", "song", "singing", "sound-effects", "sound-effect", "sfx", "foley",
})

#: HF pipeline tags whose job is to ANALYSE an input (label, detect, embed,
#: answer about it). A model filed under one of these produces none of the
#: media its free tags mention.
ANALYSIS_PIPELINES: frozenset[str] = frozenset({
    "audio-classification", "image-classification", "video-classification",
    "text-classification", "token-classification", "zero-shot-classification",
    "zero-shot-image-classification", "zero-shot-audio-classification",
    "object-detection", "zero-shot-object-detection", "feature-extraction",
    "image-feature-extraction", "audio-text-to-text", "voice-activity-detection",
    "tabular-classification", "fill-mask",
})

#: Words that mark an analysis task when they appear inside a free tag
#: (``fake_song_detection``, ``music-transcription``, ``music-understanding``,
#: ``speaker-diarization``). Compared on tag words split at - _ space.
ANALYSIS_TAG_WORDS: frozenset[str] = frozenset({
    "classification", "classifier", "detection", "detector", "diarization",
    "transcription", "understanding", "retrieval", "tagging",
})

#: Free tags that name a BACKBONE, not the product: a TTS built on an LLM is
#: tagged ``text-generation``, an ASR / music model with an encoder
#: ``feature-extraction``. They claim their mode only when the repo's own
#: pipeline_tag is absent or names that same mode.
BACKBONE_TAGS: frozenset[str] = frozenset({
    "text-generation", "text2text-generation", "feature-extraction",
    # D2e: a multimodal embedder / reranker is built on a VLM (Qwen3-VL-Embedding).
    "image-text-to-text",
})

# --- D2e: what a tag means depends on the model's MEDIUM ---------------------------
#
#: Synonyms that name a picture-editing JOB without naming the medium. Measured
#: on the live candidates (D2e): ``super-resolution`` on a singing-voice
#: converter (HQ-SVC), on a VIDEO latent upscaler, on a video IC-LoRA;
#: ``inpainting`` on a video IC-LoRA. The classifier resolves them against the
#: medium the model's other evidence names (:data:`MEDIUM_VARIANTS`).
MEDIUM_FREE_SYNONYMS: frozenset[str] = frozenset({
    "upscale", "upscaler", "super-resolution", "upscaling",
    "inpainting", "outpainting",
})

#: picture mode → the same job on a video model (None: no such job here).
MEDIUM_VARIANTS: dict[str, dict[str, Optional[str]]] = {
    "video": {"upscale": "video-upscale", "inpaint": "v2v"},
}

#: Modes a joint audio+video generator's free tags list as standalone jobs
#: (LTX-2.x tags ``text-to-audio`` / ``audio-to-audio``). Its card: "generate
#: synchronized video and audio within a single model" — sound alone is a
#: by-product of the joint output, not a product (D2e; memory 27eb333b).
JOINT_AV_SUBMODES: frozenset[str] = frozenset({"t2a", "a2a"})

#: Tag words that make a model a SPEAKER analyser (who spoke when), whose
#: uploader may still file it under automatic-speech-recognition (pyannote).
SPEAKER_ANALYSIS_WORDS: frozenset[str] = frozenset({
    "diarization", "voice-activity-detection", "speaker-change-detection",
    "overlapped-speech-detection",
})
#: …and the words that say it does transcribe after all.
TRANSCRIPTION_WORDS: frozenset[str] = frozenset({
    "speech-recognition", "asr", "transcription", "speech-to-text", "stt",
    "whisper", "lyrics-transcription",
})


def _from_sources(prefix: str) -> dict[str, tuple[str, ...]]:
    """Invert the ``sources`` column for one vocabulary: tag → mode ids.

    Derived, not hand-kept: the registry is the one place a tag is mapped, so
    the lookup tables below cannot drift from it.
    """
    out: dict[str, list[str]] = {}
    for m in _REGISTRY:
        for s in m.sources:
            kind, _, tag = s.partition(":")
            if kind == prefix and "(" not in tag:
                out.setdefault(tag, []).append(m.id)
    return {k: tuple(v) for k, v in out.items()}


#: HF pipeline vocabulary. A pipeline_tag and a task-shaped free tag use the
#: same words (LTX-2.5 lists ``image-to-video`` both ways), so both read here.
HF_TASK_TAGS: dict[str, tuple[str, ...]] = {
    **_from_sources("hf-pipeline"), **_from_sources("hf-tag")}

#: Free tags HF has no task for. Lower-case, compared after normalisation.
HF_SYNONYMS: dict[str, tuple[str, ...]] = _from_sources("synonym")

#: ComfyUI templates index ``tags``. "Audio to Video" is resolved by the
#: classifier against the template's ``io`` (image+audio → s2v-avatar).
COMFY_TEMPLATE_TAGS: dict[str, tuple[str, ...]] = _from_sources("comfy-tag")


def get(mode_id: str) -> Optional[Mode]:
    return MODES.get(mode_id)


def mode_ids() -> list[str]:
    return [m.id for m in _REGISTRY]


def variants(ids: Iterable[str]) -> list[str]:
    """What a Module DOES, as the registry says it: the variants of its known
    modes ("music", "speech", "generic" …), in registry order, each once —
    the data a caller keys behaviour on instead of a Module's id."""
    out: list[str] = []
    for mid in ordered(ids or ()):
        if MODES[mid].variant not in out:
            out.append(MODES[mid].variant)
    return out


#: The NODE a Module is, as Studio names it (design v2 §6), by what it DOES:
#: its variant's word — or, for a generic transformation, its output's. A
#: Module whose modes have none keeps its own name (studio_plan.node_name).
#: Keyed on the registry's own vocabulary, never on a Module id: a Module
#: onboarding adds gets its node's name with no code change.
VARIANT_NODES: dict[str, str] = {
    "edit": "Image", "inpaint": "Image", "first-last-frame": "Film", "speech": "Speech",
    "music": "Music", "chat": "Text", "understand": "Describe", "transcribe": "Transcribe",
    "upscale": "Upscale", "cutout": "Cut out", "segment": "Cut out", "depth": "Depth"}
GENERIC_NODES: dict[str, str] = {"image": "Image", "video": "Film", "3d": "3D object"}


def node_word(ids: Iterable[str]) -> Optional[str]:
    """The node a Module is (:data:`VARIANT_NODES`) from its modes, in
    registry order — None when none of them names one."""
    for mid in ordered(ids or ()):
        m = MODES[mid]
        word = VARIANT_NODES.get(m.variant) or (
            GENERIC_NODES.get(m.output) if m.variant == "generic" else None)
        if word:
            return word
    return None


def ordered(ids: Iterable[str]) -> list[str]:
    """Known ids, deduplicated, in registry order; unknown ids dropped."""
    want = set(ids)
    return [m.id for m in _REGISTRY if m.id in want]


def modality_of(ids: Iterable[str]) -> Optional[str]:
    """Legacy bucket of the first (registry-order) mode, or None."""
    for mid in ordered(ids):
        return MODES[mid].modality
    return None


def siblings(a: str, b: str) -> bool:
    """Same inputs AND same output: two variants of one transformation
    (i2v / flf2v; t2i / … ). A template may confirm a sibling of a mode the
    model declares; it may not add a new input or a new output (D2e)."""
    ma, mb = MODES.get(a), MODES.get(b)
    if not ma or not mb:
        return False
    return ma.output == mb.output and set(ma.inputs) == set(mb.inputs)


def output_media(mode_id: str) -> set[str]:
    """Output media of a mode; one synchronised clip counts as both."""
    m = MODES.get(mode_id)
    if not m:
        return set()
    return {"audio", "video"} if m.output == "audio+video" else {m.output}


#: Outputs that are MEDIA: a picture (a derived picture too), a clip, a sound,
#: an object. Text and an embedding vector are not.
MEDIA_OUTPUTS = frozenset({"image", "video", "audio", "3d", *PICTURE_OUTPUTS})


def makes_media(mode_id: str) -> Optional[bool]:
    """Is every output of this mode media (``MEDIA_OUTPUTS``)? None for a
    mode the registry does not know."""
    media = output_media(mode_id)
    return media <= MEDIA_OUTPUTS if media else None


def narrows(a: str, b: str) -> bool:
    """``a`` needs no input ``b`` does not take and makes nothing ``b`` does
    not make: t2v narrows i2v (drop the picture), flf2v is i2v's sibling,
    t2i narrows an editor's i2i-edit. lipsync (video + speech) does NOT
    narrow v2v or a2v — it adds an input. The D2e template test."""
    ma, mb = MODES.get(a), MODES.get(b)
    if not ma or not mb:
        return False
    return output_media(a) <= output_media(b) and set(ma.inputs) <= set(mb.inputs)


def same_job_family(a: str, b: str) -> bool:
    """``a`` is ``b``, a sibling of it, or one refines the other."""
    if a == b or siblings(a, b):
        return True
    ma, mb = MODES.get(a), MODES.get(b)
    return bool(ma and mb and (b in ma.refines or a in mb.refines))


def refined(ids: Iterable[str]) -> tuple[list[str], dict[str, str]]:
    """Drop every generic id a more specific claimed id refines.

    Returns ``(kept, dropped)`` where ``dropped`` maps the removed id to the
    id that superseded it — kept for audit, so "why is i2v not listed for
    Wan2.2-S2V" has an answer.
    """
    present = ordered(ids)
    dropped: dict[str, str] = {}
    for mid in present:
        for g in MODES[mid].refines:
            if g in present and g not in dropped:
                dropped[g] = mid
    return [m for m in present if m not in dropped], dropped


__all__ = [
    "INPUT_TYPES", "OUTPUT_TYPES", "PICTURE_OUTPUTS", "LEGACY_MODALITIES", "Mode", "MODES",
    "HF_TASK_TAGS", "HF_SYNONYMS", "COMFY_TEMPLATE_TAGS",
    "SUBJECT_SYNONYMS", "ANALYSIS_PIPELINES", "ANALYSIS_TAG_WORDS", "BACKBONE_TAGS",
    "MEDIUM_FREE_SYNONYMS", "MEDIUM_VARIANTS", "JOINT_AV_SUBMODES",
    "SPEAKER_ANALYSIS_WORDS", "TRANSCRIPTION_WORDS", "siblings", "narrows", "same_job_family",
    "get", "mode_ids", "ordered", "modality_of", "refined", "output_media",
]
