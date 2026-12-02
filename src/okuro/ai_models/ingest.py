# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Model-knowledge ingestion — build an okuro.prompting/v1 block for a
#          bundle from the artifact we already have (GGUF embedded metadata),
#          so the model's prompting manual travels with its weights (offline,
#          versioned, resolvable by bundle id). Feeds the model-conditioned
#          prompt optimizer and the Models-page "prompt-ready" badge.
# index:
#   def family_from_arch
#   def prompting_from_llm_metadata   (pure — unit-tested)
#   def read_gguf_metadata            (thin GGUF I/O)
#   def image_arch_from_weights / reconcile_image_family (image family from the
#                                     weights' own tensor names)
#   def build_prompting_block         (dispatch by capability/engine)
#   def rederive_image_family(ies)    (repair: re-read a bundle's family from its weights)
#   --- the serving recipe ---
#   def template_supports_tools
#   class RecipeHooks                 (injectable network + engine probe)
#   def repair_chat_template          (stripped template -> upstream one)
#   def llama_server_supports         (cached `llama-server --help` probe)
#   def serving_engine_args           (chat-template-file / jinja / spec-type)
# AGENT_HEADER_END -->
"""Ingest a downloaded model's prompting knowledge into its bundle.

The design (brain report "Local inference — model knowledge ingestion +
model-conditioned prompt optimization") calls for a ``prompting`` block on
``okuro.bundle/v1`` carrying the per-model prompting manual. This module builds
that block. For a GGUF LLM everything we need — chat template, context length,
stop token, tool support — is embedded in the GGUF KV metadata, so ingestion is
offline and authoritative (no base-repo guessing, no hallucination).

Family conventions (write_memory) and inheritance edges (kg_add), plus image /
TTS families, are follow-on slices; the schema here is model-agnostic so adding
a modality is one more branch, not a rewrite.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Optional

logger = logging.getLogger("okuro.ai_models.ingest")

PROMPTING_SCHEMA = "okuro.prompting/v1"

# GGUF general.architecture → okuro family slug (the KG/memory inheritance key).
# Fallback: the architecture string itself, so an unknown arch still groups.
_ARCH_FAMILY = {
    "qwen3moe": "qwen3",
    "qwen3": "qwen3",
    "qwen2moe": "qwen2",
    "qwen2": "qwen2",
    "llama": "llama",
    "mistral": "mistral",
    "mixtral": "mistral",
    "gemma2": "gemma",
    "gemma3": "gemma",
    "gemma": "gemma",
    "phi3": "phi",
    "phi2": "phi",
    "command-r": "command-r",
    "deepseek2": "deepseek",
}


def family_from_arch(arch: Optional[str], name: Optional[str] = None) -> Optional[str]:
    """Map a GGUF architecture (or model name) to an okuro family slug."""
    if arch:
        a = arch.lower()
        if a in _ARCH_FAMILY:
            return _ARCH_FAMILY[a]
        # strip a trailing "moe"/version digits and retry the base token
        base = a.rstrip("0123456789").removesuffix("moe")
        if base in _ARCH_FAMILY:
            return _ARCH_FAMILY[base]
        return a
    if name:
        return name.split("-")[0].split(".")[0].lower() or None
    return None


# Model name/tag → the domain it's specialised for. Ordered specific→general;
# first match wins. The bet: a growing fleet of small domain-expert models, and
# okuro routes a task to the best-fit LOCAL specialist (specialized_for ×
# qualified × fits-VRAM). "general" is the honest fallback for a plain chat model.
_SPECIALIZATION_RULES = [
    ("code", ("coder", "code", "codestral", "starcoder", "codegemma", "deepseek-coder")),
    ("math", ("math", "mathstral", "deepseek-math")),
    ("sql", ("sql", "text2sql", "text-to-sql")),
    ("vision", ("-vl-", "vl-", "-vl", "vision", "llava", "pixtral", "moondream", "internvl")),
    ("embedding", ("embed", "bge-", "gte-", "e5-", "nomic-embed")),
    ("reranking", ("rerank",)),
    ("translation", ("translate", "translation", "nllb", "opus-mt", "madlad", "tower")),
    ("tool-use", ("hermes", "functionary", "gorilla")),
    ("medical", ("medical", "biomed", "clinical", "meditron", "medllama")),
    ("legal", ("legal", "law-", "lawyer", "saul")),
    ("reasoning", ("-r1", "reasoner", "qwq", "deepseek-r")),
]


def specialization_from_name(name: Optional[str]) -> Optional[str]:
    """Domain a model is specialised for, from its name (or None if no name)."""
    if not name:
        return None
    n = name.lower()
    for domain, needles in _SPECIALIZATION_RULES:
        if any(k in n for k in needles):
            return domain
    return "general"


def prompting_from_llm_metadata(meta: dict) -> dict:
    """Build an okuro.prompting/v1 block from extracted LLM GGUF metadata.

    Pure function over a plain dict so it is unit-testable without a real GGUF.
    ``meta`` keys (any may be missing → the field is omitted, never guessed):
    architecture, name, base_model, context_length, chat_template, eos_token,
    bos_token.
    """
    arch = meta.get("architecture")
    template = meta.get("chat_template")
    ctx = meta.get("context_length")
    stop = [t for t in (meta.get("eos_token"),) if t]

    constraints: dict = {}
    if ctx:
        constraints["context_length"] = int(ctx)
    # A chat template that references a ``tools`` variable advertises tool-calling.
    if template:
        constraints["supports_tools"] = template_supports_tools(template)
        # …and one that honours a thinking toggle advertises reasoning control.
        rc = reasoning_control(template)
        if rc:
            constraints["reasoning"] = rc
    # Attention dims → exact GQA-aware KV-cache VRAM estimate (fitting.py).
    for k in ("n_layers", "n_kv_heads", "head_dim"):
        if meta.get(k):
            constraints[k] = int(meta[k])
    # Hybrid / sliding-window geometry (gguf_header.kv_layout): present only
    # when not every block caches the full context, so a dense model's block
    # is unchanged. nextn = multi-token-prediction heads (MTP drafting).
    if meta.get("kv_layout"):
        constraints["kv_layout"] = meta["kv_layout"]
        constraints["n_kv_layers"] = int(meta.get("n_kv_layers")
                                         or sum(g["layers"] for g in meta["kv_layout"]))
    if meta.get("nextn_predict_layers"):
        constraints["nextn_predict_layers"] = int(meta["nextn_predict_layers"])

    block: dict = {
        "schema": PROMPTING_SCHEMA,
        "family": family_from_arch(arch, meta.get("name")),
        "prompt_syntax": "chat_template",
        "constraints": constraints,
        "stop_tokens": stop,
        "provenance": [
            {
                "field": "*",
                "source": "gguf:embedded_metadata",
                "confidence": 0.95,
            }
        ],
    }
    spec = specialization_from_name(meta.get("name"))
    if spec:
        block["specialized_for"] = spec
    if template:
        block["chat_template"] = {"source": "embedded_gguf", "template": template}
    if meta.get("base_model"):
        block["base_model"] = meta["base_model"]
    if meta.get("base_model_repo"):
        block["base_model_repo"] = meta["base_model_repo"]
    return block


# Civitai baseModel string → okuro convention-family slug. Checked in order so
# a Pony/Illustrious checkpoint (both SDXL-derived) maps to its own family, not
# the generic sdxl bucket. NoobAI shares Illustrious conventions.
_IMAGE_FAMILY_RULES = [
    ("pony", "pony"),
    ("illustrious", "illustrious"),
    ("noob", "illustrious"),
    ("flux", "flux"),
    ("sd 3", "sd3"),
    ("sd3", "sd3"),
    ("sdxl", "sdxl"),
    ("sd 1", "sd15"),
    ("sd1", "sd15"),
    ("sd 2", "sd15"),
    ("sd2", "sd15"),
]
# Image families that take prose, not booru tags. Everything else image-side
# defaults to booru_tags (the SD-ecosystem norm) at lower confidence.
_NL_IMAGE_FAMILIES = {"flux", "sd3"}


def image_family(base_model: Optional[str], name: Optional[str] = None) -> Optional[str]:
    """Map a Civitai baseModel (or model name) to an okuro convention family."""
    for text in (base_model, name):
        if not text:
            continue
        t = text.lower()
        for needle, fam in _IMAGE_FAMILY_RULES:
            if needle in t:
                return fam
    return None


#: safetensors key marker -> image family, read from the weights themselves.
#: Ordered: a Flux / SD3 file can carry SD-style VAE keys too.
_IMAGE_ARCH_MARKERS = (
    ("double_blocks.", "flux"),
    ("joint_blocks.", "sd3"),
    ("conditioner.embedders.1.", "sdxl"),
    ("label_emb.", "sdxl"),
    ("cond_stage_model.", "sd15"),
    ("input_blocks.", "sd15"),
)
#: Key prefixes of the parts an all-in-one checkpoint carries besides the
#: denoiser: text encoder(s) and VAE.
_TEXT_ENCODER_KEYS = ("conditioner.", "cond_stage_model.", "text_encoders.", "text_encoder.")
_VAE_KEYS = ("first_stage_model.", "vae.")
#: SDXL descendants that keep SDXL's weights but have their own prompt dialect;
#: only a name can tell them apart.
_SDXL_DIALECTS = ("pony", "illustrious")


def _at_network_root(key: str, marker: str) -> bool:
    """``marker`` starts the network's OWN tensor name — at the key's root or
    right after a checkpoint wrapper (``model.diffusion_model.`` …, the same
    wrappers :data:`mode_classifier._ST_PREFIXES` strips). A substring match
    anywhere read MoGe's ``mask_head.input_blocks.0.weight`` as an SD 1.5
    UNet: a depth model became ``sd15`` and drove SD prompting rules."""
    from .mode_classifier import _ST_PREFIXES

    if key.startswith(marker):
        return True
    return any(key.startswith(p + marker) for p in _ST_PREFIXES)


def safetensors_keys(path: Path) -> list[str]:
    """Tensor names of a ``.safetensors`` file — its header only, never the
    weights (8 bytes of length + a JSON header)."""
    import struct

    with open(path, "rb") as f:
        head = f.read(8)
        if len(head) != 8:
            return []
        (n,) = struct.unpack("<Q", head)
        if n <= 0 or n > 256 * 1024 * 1024:
            return []
        header = json.loads(f.read(n))
    return [k for k in header if k != "__metadata__"]


def image_arch_from_weights(path: Path) -> dict:
    """``{family, denoiser_only}`` of an image weights file, from its tensor
    names: which architecture it is (Flux / SD3 / SDXL / SD 1.5) and whether
    it holds only the denoiser (a Flux finetune shipped without its text
    encoders and VAE). ``family`` None when no marker matches."""
    try:
        keys = safetensors_keys(Path(path))
    except (OSError, ValueError) as exc:
        logger.debug("image arch: header unreadable %s: %s", path, exc)
        return {"family": None, "denoiser_only": False}
    family = None
    for marker, fam in _IMAGE_ARCH_MARKERS:
        if any(_at_network_root(k, marker) for k in keys):
            family = fam
            break
    has_te = any(k.startswith(_TEXT_ENCODER_KEYS) for k in keys)
    has_vae = any(k.startswith(_VAE_KEYS) for k in keys)
    return {"family": family, "denoiser_only": bool(family and not has_te and not has_vae)}


def reconcile_image_family(named: Optional[str], arch: Optional[str]) -> Optional[str]:
    """The family the weights prove wins over the one a name suggests; a name
    only narrows SDXL to the dialect of a descendant (Pony, Illustrious)."""
    if not arch:
        return named
    if arch == "sdxl" and named in _SDXL_DIALECTS:
        return named
    return arch


def prompting_from_image_metadata(meta: dict) -> dict:
    """Build an okuro.prompting/v1 block for an image checkpoint from Civitai
    discovery metadata (already fetched — no network here).

    Pure over a plain dict. ``meta`` keys: base_model, name, trigger_words
    (Civitai trainedWords — LoRA/checkpoint activation). Family conventions
    (quality prefix, negative, params) are inherited at apply time, NOT copied
    here — this block holds only what is model-specific.
    """
    base = meta.get("base_model")
    family = image_family(base, meta.get("name"))
    if family in _NL_IMAGE_FAMILIES:
        syntax, conf = "natural_language", 0.9
    elif family:
        syntax, conf = "booru_tags", 0.9
    else:
        # unknown image checkpoint → SD-ecosystem prior, flagged low-confidence
        syntax, conf = "booru_tags", 0.5

    triggers = [w.strip() for w in (meta.get("trigger_words") or []) if w and w.strip()]
    block: dict = {
        "schema": PROMPTING_SCHEMA,
        "family": family,
        "prompt_syntax": syntax,
        "constraints": {},
        "trigger_words": triggers,
        "specialized_for": "image-generation",
        "provenance": [
            {
                "field": "prompt_syntax,family",
                "source": "civitai:base_model",
                "confidence": conf,
            }
        ],
    }
    if base:
        block["base_model"] = base
    return block


# ---------------------------------------------------------------------------
# VIDEO ingest — the family of a downloaded video-generation model
#
# A LABEL only: the lineage family a downloaded video model is filed under,
# read from the model's OWN name / repo / base_model tokens the same way the
# image family is read from Civitai's baseModel. Nothing runs or is gated by
# it — a model runs through its onboarded Recipe (Onboarding v2 P5); an
# UNRECOGNISED video model is labelled family=None.
# ---------------------------------------------------------------------------

#: Name/repo/base_model token → okuro video family slug. Ordered specific→general;
#: first match wins. Extend with a proven row (a real, verified family), never a
#: guess. ``wan2`` folds into ``wan`` (2.1 + 2.2 share the native topology).
_VIDEO_FAMILY_RULES = [
    # Wan 2.2 TI2V-5B is NOT the 14B Wan topology (its own 48-channel VAE and
    # latent node) — it must never fold into ``wan``.
    ("ti2v", "wan22-ti2v"),
    ("wan2", "wan"),
    ("wan", "wan"),
    ("ltx", "ltx"),
    ("hunyuanvideo", "hunyuan"),
    ("hunyuan", "hunyuan"),
    ("svd", "svd"),
    ("stable-video", "svd"),
    ("animatediff", "animatediff"),
    ("mochi", "mochi"),
    ("cogvideo", "cogvideo"),
]


def video_family(base_model: Optional[str], name: Optional[str] = None) -> Optional[str]:
    """Map a video model's name / base_model to an okuro video family, or None.

    None means okuro does not recognise this as a known video family — the
    caller must fail loud, never guess a topology.
    """
    for text in (name, base_model):
        if not text:
            continue
        t = text.lower()
        for needle, fam in _VIDEO_FAMILY_RULES:
            if needle in t:
                return fam
    return None


def prompting_from_video_metadata(meta: dict) -> dict:
    """Build an okuro.prompting/v1 block for a video checkpoint from discovery
    metadata (already fetched — no network here).

    Pure over a plain dict. ``meta`` keys: base_model, name. Video prompting is
    natural-language (every current video family takes prose); the family drives
    which ComfyUI topology serves it. An unknown family is recorded as ``None``
    at low confidence rather than guessed.
    """
    name = meta.get("name")
    base = meta.get("base_model")
    family = video_family(base, name)
    conf = 0.9 if family else 0.5
    block: dict = {
        "schema": PROMPTING_SCHEMA,
        "family": family,
        "prompt_syntax": "natural_language",
        "constraints": {},
        "specialized_for": "video-generation",
        "provenance": [
            {
                "field": "family",
                "source": "video:name_base_model",
                "confidence": conf,
            }
        ],
    }
    if base:
        block["base_model"] = base
    return block


# ---------------------------------------------------------------------------
# TTS ingest — the serving contract for a downloaded voice model
#
# A TTS bundle carries no chat template and no booru syntax; what it needs is a
# SERVING contract: which engine family renders it, at what sample rate, and
# which voices it exposes. Like the LLM arch table and the image family rules,
# the engine family is read from the model's OWN architecture/files, never from
# a per-model list — a new engine is a row here, added only when its
# architecture string (or file shape) is verified.
# ---------------------------------------------------------------------------

#: Architecture / model_type token (config.json ``model_type`` or the first
#: ``architectures`` entry, lowercased and de-punctuated) → okuro TTS engine
#: family. The two verified engines today; extend with a proven row, never a
#: guess.
_TTS_ARCH_FAMILY = {
    "qwen3tts": "qwen",
    "qwen3ttscustomvoice": "qwen",
    "qwentts": "qwen",
    "kokoro": "kokoro",
}

#: Output sample rate per engine family (Hz). Data, so the qualifier and the
#: resolver read one number rather than each hardcoding it.
_TTS_SAMPLE_RATE = {"kokoro": 24_000, "qwen": 24_000}


def tts_engine_family(arch: Optional[str],
                      files: Optional[Iterable[str]] = None) -> Optional[str]:
    """okuro TTS engine family from the model's own architecture + file shape.

    First the declared architecture / model_type, mapped through
    :data:`_TTS_ARCH_FAMILY`. Failing that, a STRUCTURAL signal read from the
    file names the download produced: an ``.onnx`` weights file beside a
    voice-bank binary is a Kokoro-class named-voice ONNX TTS. ``None`` when
    neither says — the qualifier then fails loud rather than guessing a backend.
    """
    if arch:
        a = re.sub(r"[^a-z0-9]+", "", arch.lower())
        for token, fam in _TTS_ARCH_FAMILY.items():
            if token in a:
                return fam
    names = [Path(str(f)).name.lower() for f in (files or [])]
    has_onnx = any(n.endswith(".onnx") for n in names)
    has_voice_bank = any(("voice" in n or "speaker" in n) for n in names)
    if has_onnx and has_voice_bank:
        return "kokoro"
    return None


def tts_from_metadata(meta: dict) -> dict:
    """Build an okuro.prompting/v1 block for a TTS bundle from its own metadata.

    Pure over a plain dict so it is unit-testable without a real model.
    ``meta`` keys: architecture (config model_type / first architectures entry),
    name, files ([names] the download produced), voices ([voice ids] the model
    declares, if any). Engine family + sample rate are DERIVED from the model,
    not copied from a per-model list; a family okuro has no engine for stays
    ``None`` (the qualifier fails loud, no guess).
    """
    arch = meta.get("architecture")
    files = meta.get("files") or []
    family = tts_engine_family(arch, files)
    sr = _TTS_SAMPLE_RATE.get(family)
    voices = [str(v).strip() for v in (meta.get("voices") or []) if v and str(v).strip()]
    return {
        "schema": PROMPTING_SCHEMA,
        "family": family,
        "prompt_syntax": "text",
        "specialized_for": "speech-synthesis",
        "constraints": {},
        # The serving contract the tts qualifier + resolver read.
        "tts": {"engine": family, "sample_rate": sr, "voices": voices},
        "provenance": [{
            "field": "family,engine,sample_rate",
            "source": "tts:config+files",
            "confidence": 0.9 if family else 0.4,
        }],
    }


def read_gguf_metadata(gguf_path: Path) -> dict:
    """Extract the prompting-relevant KV fields from a GGUF file.

    Thin I/O over gguf.GGUFReader. Context length is architecture-prefixed
    (``<arch>.context_length``); the eos token is stored as an id we resolve to
    a string via the embedded vocab.
    """
    import gguf

    reader = gguf.GGUFReader(str(gguf_path))

    def field(name: str):
        f = reader.get_field(name)
        return f.contents() if f is not None else None

    arch = field("general.architecture")
    meta: dict = {
        "architecture": arch,
        "name": field("general.name"),
        "base_model": field("general.base_model.0.name"),
        "chat_template": field("tokenizer.chat_template"),
    }
    if arch:
        meta["context_length"] = field(f"{arch}.context_length")
        # Attention dims for an EXACT, GQA-aware KV-cache VRAM estimate. head_dim
        # is stored explicitly on some archs (Qwen sets key_length); else derive
        # it from hidden/head_count. n_kv_heads may be a per-layer list — take
        # the max (worst case) so the estimate never under-counts.
        n_layers = field(f"{arch}.block_count")
        n_heads = field(f"{arch}.attention.head_count")
        n_kv_heads = field(f"{arch}.attention.head_count_kv")
        hidden = field(f"{arch}.embedding_length")
        key_length = field(f"{arch}.attention.key_length")
        if isinstance(n_kv_heads, (list, tuple)) and n_kv_heads:
            n_kv_heads = max(int(x) for x in n_kv_heads)
        head_dim = None
        if key_length:
            head_dim = int(key_length)
        elif hidden and n_heads:
            head_dim = int(hidden) // int(n_heads)
        if n_layers:
            meta["n_layers"] = int(n_layers)
        if n_kv_heads:
            meta["n_kv_heads"] = int(n_kv_heads)
        elif n_heads:
            meta["n_kv_heads"] = int(n_heads)  # no GQA → kv heads = attn heads
        if head_dim:
            meta["head_dim"] = head_dim

    eos_id = field("tokenizer.ggml.eos_token_id")
    tokens = field("tokenizer.ggml.tokens")
    if eos_id is not None and tokens is not None and 0 <= int(eos_id) < len(tokens):
        meta["eos_token"] = tokens[int(eos_id)]

    # The HF repo the weights descend from, when the converter recorded it —
    # the first upstream place template repair looks for a chat template.
    repo = _repo_from_url(field("general.base_model.0.repo_url"))
    if repo:
        meta["base_model_repo"] = repo

    # KV geometry + MTP heads come from the SAME reader the placement fit
    # uses, so a bundle's VRAM figure and model_fit's can never disagree
    # about which blocks cache what.
    try:
        from okuro.ai_models.gguf_header import attention_dims

        dims = attention_dims(str(gguf_path)) or {}
    except Exception as exc:  # noqa: BLE001 — geometry is an enrichment
        logger.debug("ingest: kv geometry unreadable for %s: %s", gguf_path, exc)
        dims = {}
    for k in ("kv_layout", "n_kv_layers", "nextn_predict_layers"):
        if dims.get(k):
            meta[k] = dims[k]
    return meta


def build_prompting_block(bundle, *, entry=None, storage=None) -> Optional[dict]:
    """Dispatch by capability → an okuro.prompting/v1 block, or None.

    LLM/VLM: read the embedded GGUF metadata (offline, authoritative).
    Image: derive from the ``entry`` CatalogEntry's Civitai metadata (baseModel
    → family, trainedWords → trigger words) — no GGUF, so the entry is the
    source. TTS: derive the engine family + sample rate from the model's own
    config.json / file shape (offline).
    """
    from okuro.ai_models.bundle import Bundle  # local import avoids a cycle

    assert isinstance(bundle, Bundle)

    from okuro.ai_models.family import record_family

    if bundle.capability == "tts":
        block = _tts_block_for_bundle(bundle)
        record_family(bundle.id, block.get("family"), None)
        return block

    if bundle.capability == "image" and entry is not None:
        block = prompting_from_image_metadata({
            "base_model": getattr(entry, "base_model", None),
            "name": getattr(entry, "display_name", None) or bundle.display_name,
            # Civitai trainedWords are carried on the entry as capabilities.
            "trigger_words": list(getattr(entry, "capabilities", []) or []),
        })
        _apply_weights_family(bundle, block)
        # A model's prompting is researched by its onboarding and kept in its
        # Recipe (prompt.rewrite, the model-prompting-expert method) — never
        # an install-time, family-keyed LLM call (Onboarding v2 P5).
        record_family(bundle.id, block.get("family"), block.get("base_model"))
        return block

    if bundle.capability == "video":
        # Video family from the model's OWN name / base_model (HF repo, mostly —
        # not Civitai). No entry required: fall back to the bundle's display name
        # / id so an adopted-on-disk model still resolves a family.
        block = prompting_from_video_metadata({
            "base_model": getattr(entry, "base_model", None),
            "name": (getattr(entry, "display_name", None)
                     or bundle.display_name or bundle.id),
        })
        record_family(bundle.id, block.get("family"), block.get("base_model"))
        return block

    gguf_files = [f for f in bundle.files if f.name.lower().endswith(".gguf")]
    if bundle.capability in ("llm", "vlm") and gguf_files:
        gguf_files.sort(key=lambda f: (f.role != "weights", f.name))
        path = bundle.path / "files" / gguf_files[0].name
        if not path.exists():
            logger.warning("ingest: gguf missing for %s at %s", bundle.id, path)
            return None
        try:
            meta = read_gguf_metadata(path)
        except Exception as exc:  # never fail a pull on ingest trouble
            logger.warning("ingest: gguf metadata read failed for %s: %s", bundle.id, exc)
            return None
        block = prompting_from_llm_metadata(meta)
        # Persist the relations + family tier (KG edges + convention memory) so
        # future merges of this family inherit without re-deriving. Non-fatal.
        record_family(bundle.id, block.get("family"), block.get("base_model"))
        return block
    return None


def _apply_weights_family(bundle, block: dict) -> None:
    """Correct an image block's family by the primary weights' own tensors.

    A name is a hint ("cyberrealisticXL" names no family, "CyberRealistic"
    is SD 1.5); the weights are the fact. Recorded with its own provenance.
    """
    primary = [f for f in bundle.files
               if f.role == "weights" and f.name.lower().endswith((".safetensors", ".sft"))]
    if not primary:
        return
    arch = image_arch_from_weights(bundle.path / "files" / primary[0].name)
    family = reconcile_image_family(block.get("family"), arch["family"])
    if not arch["family"]:
        return
    if family != block.get("family"):
        block["family"] = family
        block["prompt_syntax"] = ("natural_language" if family in _NL_IMAGE_FAMILIES
                                  else "booru_tags")
    block.setdefault("provenance", []).append(
        {"field": "family", "source": "weights:safetensors_header", "confidence": 0.95,
         "arch": arch["family"], "denoiser_only": arch["denoiser_only"]})


_WEIGHTS_FAMILY_SOURCE = "weights:safetensors_header"


def rederive_image_family(bundle) -> Optional[dict]:
    """Re-read an image bundle's family from its weights with the CURRENT
    rules, the way :func:`build_prompting_block` sets it at pull/adopt.

    Only a family the weights decided (a ``weights:safetensors_header``
    provenance row) is re-derived — one set by hand, by component adopt or by
    research is left alone. The name side is the bundle's ``base_model`` /
    display name. An architecture no rule recognises stays UNKNOWN (``None``):
    a family drives prompting (``family.inherit``), so it is never defaulted.

    Mutates ``bundle.prompting`` and returns ``{id, before, after}`` when the
    family changes; ``None`` when there is nothing to change."""
    block = bundle.prompting or {}
    if bundle.capability != "image" or not any(
            (p or {}).get("source") == _WEIGHTS_FAMILY_SOURCE
            for p in block.get("provenance") or []):
        return None
    primary = [f for f in bundle.files
               if f.role == "weights" and f.name.lower().endswith((".safetensors", ".sft"))]
    if not primary:
        return None
    arch = image_arch_from_weights(bundle.path / "files" / primary[0].name)
    named = image_family(block.get("base_model"), bundle.display_name or bundle.id)
    family = reconcile_image_family(named, arch["family"])
    before = block.get("family")
    if family == before:
        return None
    new = dict(block)
    new["family"] = family
    if family in _NL_IMAGE_FAMILIES:
        new["prompt_syntax"] = "natural_language"
    elif family:
        new["prompt_syntax"] = "booru_tags"
    prov = [p for p in block.get("provenance") or []
            if (p or {}).get("source") != _WEIGHTS_FAMILY_SOURCE]
    prov.append({"field": "family", "source": _WEIGHTS_FAMILY_SOURCE, "confidence": 0.95,
                 "arch": arch["family"], "denoiser_only": arch["denoiser_only"],
                 "rederived": True})
    new["provenance"] = prov
    bundle.prompting = new
    return {"id": bundle.id, "before": before, "after": family, "arch": arch["family"]}


def rederive_image_families(root=None, *, dry_run: bool = False) -> list[dict]:
    """:func:`rederive_image_family` over every bundle in the store; each
    changed manifest is rewritten through ``write_bundle`` unless ``dry_run``.
    Rows carry ``written``."""
    from okuro.ai_models.bundle import scan_bundles, write_bundle

    rows: list[dict] = []
    for b in scan_bundles(root):
        try:
            row = rederive_image_family(b)
        except Exception as exc:  # noqa: BLE001 — one unreadable header never stops the sweep
            rows.append({"id": b.id, "error": str(exc), "written": False})
            continue
        if row is None:
            continue
        if not dry_run:
            write_bundle(b, root=b.path.parent)
        row["written"] = not dry_run
        rows.append(row)
    return rows


def _tts_block_for_bundle(bundle) -> dict:
    """okuro.prompting/v1 TTS block for ``bundle``, from its OWN files (offline).

    Reads a ``config.json`` if the download shipped one (``model_type`` /
    ``architectures`` → engine family), lists the file names (the structural
    signal for an ONNX voice model) and any voice ids the model declares, then
    :func:`tts_from_metadata`. No network, no guessing beyond the verified
    architecture table.
    """
    files = [f.name for f in bundle.files]
    meta: dict = {"name": bundle.display_name or bundle.id, "files": files}

    cfg = next((f for f in bundle.files
                if Path(f.name).name.lower() == "config.json"), None)
    if cfg is not None:
        cfg_path = bundle.path / "files" / cfg.name
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            arch = data.get("model_type") or (
                (data.get("architectures") or [None])[0])
            if arch:
                meta["architecture"] = arch
            # Some cards declare their voices/speakers inline; carry them if so.
            for key in ("speakers", "voices", "speaker_ids", "voice_ids"):
                val = data.get(key)
                if isinstance(val, dict):
                    meta["voices"] = list(val.keys())
                    break
                if isinstance(val, list):
                    meta["voices"] = val
                    break
        except Exception as exc:  # noqa: BLE001 — a bad config never fails a pull
            logger.debug("tts ingest: config.json unreadable for %s: %s",
                         bundle.id, exc)

    return tts_from_metadata(meta)


_HF_REPO_URL = re.compile(r"huggingface\.co/([A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-]+)")


def _repo_from_url(url) -> Optional[str]:
    """``https://huggingface.co/Org/Name`` → ``Org/Name`` (else None)."""
    if not url or not isinstance(url, str):
        return None
    m = _HF_REPO_URL.search(url)
    return m.group(1) if m else None


# ---------------------------------------------------------------------------
# The serving recipe — what the engine needs beyond the weights
#
# A repackaged GGUF (abliterated, merged, re-quantised) often ships a STRIPPED
# chat template: measured 2026-09-22, Qwen3.8-27B-OBLITERATED embeds 506 chars
# that render no tool schema and drop role=tool messages, so tool calling
# silently fails (prompt_tokens=23 with a schema attached). Serving it with the
# base model's own template via --chat-template-file fixes it (measured:
# finish_reason=tool_calls, the tool result reaches the model).
# ---------------------------------------------------------------------------

TEMPLATE_FILE = "chat_template.jinja"

_TOOLS_RE = re.compile(r"\btools\b")
_SPECIAL_TOKEN_RE = re.compile(r"<\|[^|<>\s]{1,40}\|>")

#: Reasoning ("thinking") models emit a chain of thought before the answer, and
#: a chat template that honours a toggle lets a caller turn it off. Each entry
#: is (regex that proves the template reads the toggle, the kwarg name, the
#: value that DISABLES thinking). Detected from the template string, the same
#: way tool support is — no model list to keep in sync. Qwen3 is the first; add
#: a row when a new family's toggle is verified in its template, never guessed.
_REASONING_TOGGLES = (
    (re.compile(r"\benable_thinking\b"), "enable_thinking", False),
)

#: How far up a card's base_model chain repair walks (repack -> finetune ->
#: base is two hops).
_MAX_BASE_HOPS = 2
_MAX_CANDIDATES = 8


def template_supports_tools(template: Optional[str]) -> bool:
    """A chat template renders tool schemas only if it reads ``tools``."""
    return bool(template) and bool(_TOOLS_RE.search(template))


def reasoning_control(template: Optional[str]) -> Optional[dict]:
    """How to turn a reasoning model's thinking OFF, read from its template.

    A thinking model (Qwen3, …) spends output tokens on a chain of thought
    before the answer; on an open-ended prompt it can spend the WHOLE budget
    thinking and emit no answer at all — measured 2026-09-24: content 0 chars,
    reasoning 6,526, finish=length. For a tool-using agent the tools ARE the
    reasoning, so okuro's chat/agent path wants thinking off by default.

    Returns ``{"kwarg", "off_value"}`` — the ``chat_template_kwargs`` entry that
    disables thinking — when the template honours a known toggle, else ``None``
    (not a reasoning model, or one whose thinking cannot be switched off, e.g.
    a distilled-R1). Detection is from the template string, like tool support,
    so no per-model list drifts.
    """
    if not template:
        return None
    for pattern, kwarg, off_value in _REASONING_TOGGLES:
        if pattern.search(template):
            return {"kwarg": kwarg, "off_value": off_value}
    return None


def _same_dialect(embedded: Optional[str], candidate: str) -> bool:
    """Guard against a base_model that names a DIFFERENT tokenizer family.

    If the embedded template uses special tokens (``<|im_start|>``), an
    upstream template that uses none of them would format prompts the
    weights were never trained on. No tokens to compare = no objection.
    """
    tokens = set(_SPECIAL_TOKEN_RE.findall(embedded or ""))
    return not tokens or any(t in candidate for t in tokens)


@dataclass
class RecipeHooks:
    """The side effects of building a serving recipe, injectable for tests.

    ``fetch(repo) -> (template_text | None, url | None)`` — raise on network
    trouble. ``card_lookup(repo) -> [base_model repo ids]``. ``engine_help()``
    -> the ``llama-server --help`` text. ``None`` = the real implementation.
    """

    fetch: Optional[Callable[[str], tuple]] = None
    card_lookup: Optional[Callable[[str], list]] = None
    engine_help: Optional[Callable[[], str]] = None


def _hf_token(storage=None):
    try:
        from okuro.ai_models.credentials import resolve_token

        return resolve_token("huggingface", storage)
    except Exception:  # noqa: BLE001 — anonymous is a valid fallback
        return None


def _hf_fetch_template(repo_id: str, storage=None) -> tuple:
    """``(template, url)`` from a HuggingFace repo, or ``(None, None)``.

    ``chat_template.jinja`` first (what current transformers writes), then the
    ``chat_template`` key of ``tokenizer_config.json`` — a string, or a list
    of named templates of which one that renders tools is preferred.
    """
    from huggingface_hub import hf_hub_download
    from huggingface_hub.errors import EntryNotFoundError

    from .source_http import hf_identity

    token = _hf_token(storage)
    ident = hf_identity("chat-template")
    base = f"https://huggingface.co/{repo_id}/resolve/main"
    try:
        path = hf_hub_download(repo_id, TEMPLATE_FILE, token=token, **ident)
        return Path(path).read_text(encoding="utf-8"), f"{base}/{TEMPLATE_FILE}"
    except EntryNotFoundError:
        pass
    try:
        path = hf_hub_download(repo_id, "tokenizer_config.json", token=token, **ident)
    except EntryNotFoundError:
        return None, None
    tpl = json.loads(Path(path).read_text(encoding="utf-8")).get("chat_template")
    if isinstance(tpl, list):
        named = [t.get("template") for t in tpl
                 if isinstance(t, dict) and isinstance(t.get("template"), str)]
        tpl = next((t for t in named if template_supports_tools(t)),
                   named[0] if named else None)
    if not isinstance(tpl, str):
        return None, None
    return tpl, f"{base}/tokenizer_config.json"


def _hf_card_base_models(repo_id: str, storage=None) -> list:
    """The ``base_model`` entries of a repo's model card (may be empty)."""
    from huggingface_hub import HfApi

    from .source_http import hf_identity

    info = HfApi(**hf_identity("model-source")).model_info(repo_id, token=_hf_token(storage))
    card = getattr(info, "card_data", None)
    bm = card.get("base_model") if card is not None else None
    if isinstance(bm, str):
        return [bm]
    return [b for b in (bm or []) if isinstance(b, str)]


def repair_chat_template(block: dict, *, dest_dir: Path,
                         source_repo: Optional[str] = None,
                         base_hints: Iterable[str] = (),
                         hooks: Optional[RecipeHooks] = None,
                         storage=None) -> dict:
    """Replace a template that cannot do tools with its upstream original.

    Runs only when the embedded template does NOT render tools. Candidates,
    breadth-first: the repo the weights came from, the GGUF's own
    ``general.base_model`` repo, ``base_hints`` (the catalog entry's card
    ``base_model``), then — up to two hops — each candidate's card
    ``base_model``. The first template that renders tools AND speaks the same
    special-token dialect is written to ``dest_dir/chat_template.jinja`` and
    recorded in ``block["chat_template"]`` (repo, url, sha256, what it
    replaced); ``supports_tools`` becomes True.

    Never raises. On any failure the embedded template stays, supports_tools
    stays False, and ``block["chat_template"]["repair"]`` says what was tried
    and why each candidate failed. Returns ``{"status", ...}``.
    """
    hooks = hooks or RecipeHooks()
    constraints = block.setdefault("constraints", {})
    current = block.get("chat_template") or {}
    embedded = current.get("template")
    if template_supports_tools(embedded):
        return {"status": "not-needed"}

    fetch = hooks.fetch or (lambda repo: _hf_fetch_template(repo, storage))
    card_lookup = hooks.card_lookup or (lambda repo: _hf_card_base_models(repo, storage))

    queue: list[tuple[str, int]] = []
    for repo in (source_repo, block.get("base_model_repo"), *list(base_hints or ())):
        if repo and isinstance(repo, str) and "/" in repo:
            queue.append((repo, 0))
    seen: set[str] = set()
    tried: list[str] = []
    reasons: list[str] = []
    while queue and len(tried) < _MAX_CANDIDATES:
        repo, hop = queue.pop(0)
        if repo in seen:
            continue
        seen.add(repo)
        tried.append(repo)
        try:
            text, url = fetch(repo)
        except Exception as exc:  # noqa: BLE001 — network trouble degrades
            text, url = None, None
            reasons.append(f"{repo}: fetch failed ({type(exc).__name__}: {exc})")
        else:
            if not text:
                reasons.append(f"{repo}: no chat template published")
            elif not template_supports_tools(text):
                reasons.append(f"{repo}: template renders no tools "
                               f"({len(text)} chars)")
            elif not _same_dialect(embedded, text):
                reasons.append(f"{repo}: template uses different special "
                               f"tokens than the weights' own")
            else:
                return _adopt_template(block, dest_dir, repo, url, text,
                                       source_repo, current, tried)
        if hop < _MAX_BASE_HOPS:
            try:
                parents = card_lookup(repo) or []
            except Exception as exc:  # noqa: BLE001
                parents = []
                reasons.append(f"{repo}: card lookup failed "
                               f"({type(exc).__name__}: {exc})")
            queue.extend((p, hop + 1) for p in parents
                         if isinstance(p, str) and "/" in p)

    if not tried:
        reasons.append("no upstream repo known — the GGUF names no base model "
                       "and no source repo was given")
    constraints["supports_tools"] = False
    report = {"status": "failed", "tried": tried, "reasons": reasons}
    block["chat_template"] = {**current, "repair": report}
    logger.warning("chat template not repaired (tool calling stays off): %s",
                   "; ".join(reasons))
    return report


def _adopt_template(block: dict, dest_dir: Path, repo: str, url: Optional[str],
                    text: str, source_repo: Optional[str], replaced: dict,
                    tried: list) -> dict:
    """Write the chosen template into the bundle and record where it came from."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    dst = dest_dir / TEMPLATE_FILE
    if dst.is_symlink():          # a linked store file — never write through it
        dst.unlink()
    data = text.encode("utf-8")
    dst.write_bytes(data)
    sha = hashlib.sha256(data).hexdigest()
    block["chat_template"] = {
        "source": "source_repo" if repo == source_repo else "base_model",
        "repo": repo,
        "url": url,
        "file": TEMPLATE_FILE,
        "bytes": len(data),
        "sha256": sha,
        "replaces": {
            "source": replaced.get("source") or "embedded_gguf",
            "chars": len(replaced.get("template") or ""),
            "supports_tools": False,
        },
    }
    block.setdefault("constraints", {})["supports_tools"] = True
    block.setdefault("provenance", []).append({
        "field": "chat_template,supports_tools",
        "source": url or f"huggingface:{repo}",
        "confidence": 0.9,
    })
    return {"status": "repaired", "repo": repo, "url": url, "bytes": len(data),
            "sha256": sha, "tried": tried}


# --- the engine probe: which flags THIS llama-server understands -------------

_HELP_CACHE: dict = {}


def llama_server_help(binary: str = "llama-server") -> str:
    """``llama-server --help`` text, probed once per binary build.

    Cached by resolved path + mtime, so a rebuilt binary is probed again.
    ``CUDA_VISIBLE_DEVICES=""`` keeps the probe off every GPU — printing the
    usage must never initialise a device.
    """
    path = shutil.which(binary)
    if not path:
        return ""
    try:
        key = (os.path.realpath(path), os.stat(path).st_mtime_ns)
    except OSError:
        return ""
    if key in _HELP_CACHE:
        return _HELP_CACHE[key]
    try:
        out = subprocess.run([path, "--help"], capture_output=True, text=True,
                             timeout=30,
                             env={**os.environ, "CUDA_VISIBLE_DEVICES": ""})
        text = (out.stdout or "") + (out.stderr or "")
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("llama-server --help probe failed: %s", exc)
        text = ""
    _HELP_CACHE[key] = text
    return text


def llama_server_supports(token: str, *,
                          engine_help: Optional[Callable[[], str]] = None) -> bool:
    """Does this host's llama-server list ``token`` (e.g. ``draft-mtp``)?"""
    text = (engine_help or llama_server_help)() or ""
    return bool(re.search(rf"(?<![\w-]){re.escape(token)}(?![\w-])", text))


def serving_engine_args(block: Optional[dict], *, engine: Optional[str],
                        files_dir: Path,
                        hooks: Optional[RecipeHooks] = None) -> dict:
    """The llama-server flags the prompting block implies.

    - a repaired template -> ``chat-template-file`` (absolute) + ``jinja``
    - MTP heads (``nextn_predict_layers`` > 0) and a binary that lists
      ``draft-mtp`` -> ``spec-type draft-mtp`` (measured: 45 -> 91-96 tok/s,
      87-90% draft acceptance on Qwen3.8-27B)

    Other engines get nothing: these are llama-server flags.
    """
    if engine != "llama-server" or not block:
        return {}
    hooks = hooks or RecipeHooks()
    args: dict = {}
    tpl = block.get("chat_template") or {}
    if tpl.get("file") and (files_dir / tpl["file"]).is_file():
        args["chat-template-file"] = str(files_dir / tpl["file"])
        args["jinja"] = True
    nextn = (block.get("constraints") or {}).get("nextn_predict_layers")
    if nextn and int(nextn) > 0 and llama_server_supports(
            "draft-mtp", engine_help=hooks.engine_help):
        args["spec-type"] = "draft-mtp"
    return args
