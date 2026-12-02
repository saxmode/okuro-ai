# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Candidate mode classifier — turn the evidence a source already
#          publishes into mode claims, each carrying {source, rung, confidence,
#          evidence}. Five rungs, cheapest and most precise first; escalation
#          stops at the first high-confidence hit.
# index:
#   class ModeClaim | class ModeEvidence | class Classification
#   def evidence_from_hf | def evidence_from_civitai
#   def template_inputs | def template_tag_modes   (one template → its modes)
#   def rung1_comfy_templates   (pure over a SUPPLIED index — fetching is D3)
#   def rung2_civitai
#   def rung3_hf                (pipeline_tag + all tags + synonyms + base inheritance)
#   def consistency_filter | def model_medium | ARCH_MODES   (D2d/D2e: what it IS vs what a tag says)
#   def rung4_header | def read_header | def safetensors_fingerprint
#   def published_gguf_header   (the source's own GGUF header read: HF gguf.architecture)
#   def chat_template_claims    (last resort: HF `conversational`, no task stated)
#   def safetensors_is_adapter
#   class CardReadPolicy | class CardReader   (rung 5, DISABLED by default)
#   def classify                (D2e: templates corroborate; refinement per origin)
# AGENT_HEADER_END -->
"""Mode classification ladder (Discovery v2, package D2; research 37c556ab §2c).

=====  ==========================================  ==========  ==============
Rung   Evidence                                    Confidence  Cost
=====  ==========================================  ==========  ==============
1      ComfyUI template ``tags`` (+ ``io``)        0.90        in memory
2      Civitai ``baseModel`` / ``type``            0.85        in memory
3      HF ``pipeline_tag`` + ALL ``tags`` +        0.60–0.75   in memory
       synonym map + ``base_model`` inheritance
4      Header fingerprint (GGUF                    0.80–0.85   header read
       ``general.architecture``; safetensors
       tensor names / shapes)
5      Local-LLM card read (DISABLED by default)   0.60        GPU lease
=====  ==========================================  ==========  ==============

**Stop rule.** Rungs 1–3 read metadata already in hand, so all three are
evaluated and merged — a template proves i2v/t2v/flf2v for LTX-2.5, and only
the HF tags carry its v2a; dropping either would lose a true mode. Escalation
to the rungs that COST something (4: file I/O, 5: GPU) stops at the first
claim with confidence >= :data:`HIGH_CONFIDENCE`. The reported ``rung`` is
the lowest rung holding a high-confidence claim, else the lowest rung that
claimed anything.

**Inheritance.** A quant / finetune inherits its base model's modes (rung 3,
0.60) unless rung 1–2 evidence for the repo itself exists and disagrees — then
the inherited claims that rung 1–2 does not confirm are dropped.

**Refinement.** A specific id supersedes the generic id it refines
(:func:`okuro.ai_models.modes.refined`): ``s2v`` + ``image-to-video`` is an
avatar model, not plain i2v.

No network, no GPU, no database. Every input is supplied by the caller.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable, Iterable, Optional

from . import modes as M

HIGH_CONFIDENCE = 0.8

CONF_TEMPLATE = 0.90
CONF_CIVITAI = 0.85
CONF_HF_TAG = 0.75        # task-shaped tag in the multi-valued `tags` list
CONF_HF_PIPELINE = 0.70   # single-valued, sometimes understated (S2V)
CONF_SYNONYM = 0.70
CONF_INHERITED = 0.60
CONF_GGUF_LLM = 0.85
CONF_GGUF_DIFFUSION = 0.80
CONF_CARD_LLM = 0.60
#: A safetensors rule that names one specific network (Wan S2V's audio
#: injector, Hunyuan3D's image-conditioned shape DiT).
CONF_ST_NETWORK = 0.80
#: A safetensors rule that names an ARCHITECTURE family (Wan DiT, LTX DiT, SD
#: UNet). It reports the base network's native modes; a fine-tune can
#: repurpose the same tensors (X-Dub is a Wan TI2V-5B dubbing model, KeySync
#: an SVD lip-sync model), so this stays below HIGH_CONFIDENCE: it never
#: decides on its own and never stops the ladder.
CONF_ST_ARCH = 0.70


@dataclass(frozen=True)
class ModeClaim:
    """One piece of evidence that a model has a mode."""

    mode: str
    source: str        # e.g. "comfy-template:video_ltx2_5_i2v", "hf-tag:s2v"
    rung: int
    confidence: float
    evidence: str = ""

    def to_dict(self) -> dict:
        return {"mode": self.mode, "source": self.source, "rung": self.rung,
                "confidence": self.confidence, "evidence": self.evidence}


@dataclass
class ModeEvidence:
    """Everything the ladder may read about one model. All optional."""

    source: str = ""                       # huggingface | civitai | local
    repo_id: str = ""
    name: str = ""                         # display / file name
    pipeline_tag: Optional[str] = None
    tags: list[str] = field(default_factory=list)
    base_models: list[str] = field(default_factory=list)
    civitai_base_model: Optional[str] = None
    civitai_type: Optional[str] = None
    header: Optional[dict] = None          # {"format": "gguf", "kv": {...}}
    card_text: Optional[str] = None        # README, for rung 5 only
    # D2d — what the model IS, read only to check that a tag's claim fits it.
    library_name: Optional[str] = None
    gguf_arch: Optional[str] = None        # HF ``gguf.architecture``
    architectures: list[str] = field(default_factory=list)  # config.architectures
    diffusers_class: Optional[str] = None  # ``diffusers:<Pipeline>`` tag / config
    base_relation: Optional[str] = None    # adapter | finetune | quantized | merge
    #: D2e — the relation per base, from ``base_model:<relation>:<repo>`` tags.
    #: A base named only by the card has no entry (relation unknown).
    base_relations: dict[str, str] = field(default_factory=dict)
    #: D2e — a Civitai version's own name ("… Inpainting v2"), which says what
    #: THIS file is; the model's user tags describe every version at once.
    variant_name: Optional[str] = None
    #: A Civitai version's showcase — what its uploader posted it with:
    #: "video" or "image" (most of its showcase items), None without one.
    civitai_showcase: Optional[str] = None


@dataclass
class Classification:
    modes: list[str] = field(default_factory=list)
    claims: list[ModeClaim] = field(default_factory=list)
    rung: Optional[int] = None
    refined_away: dict[str, str] = field(default_factory=dict)
    #: D2d — templates that load this model as a HELPER (a VAE, text encoder,
    #: background remover … inside another model's workflow). A relation, not
    #: a producing mode: BiRefNet is helper_of the 3D templates, it is not i23d.
    helper_of: list[str] = field(default_factory=list)
    #: D2d — claims the consistency rules removed, with the rule, for audit.
    rejected: list[dict] = field(default_factory=list)

    def mode_rungs(self) -> dict[str, int]:
        """Best (lowest) rung per kept mode."""
        out: dict[str, int] = {}
        for c in self.claims:
            if c.mode in self.modes:
                out[c.mode] = min(out.get(c.mode, 99), c.rung)
        return out

    def claims_for(self, mode: str) -> list[ModeClaim]:
        return [c for c in self.claims if c.mode == mode]

    def to_dict(self) -> dict:
        out = {"modes": list(self.modes), "rung": self.rung,
               "claims": [c.to_dict() for c in self.claims],
               "refined_away": dict(self.refined_away)}
        if self.helper_of:
            out["helper_of"] = list(self.helper_of)
        if self.rejected:
            out["rejected"] = list(self.rejected)
        return out


def _norm(s: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower())


# --- evidence builders -------------------------------------------------------

_BASE_TAG = re.compile(r"^base_model:(?:(adapter|finetune|quantized|merge):)?(.+)$")

#: Publishers whose repos are other models' weights in another packaging
#: ("Repackaged model files for ComfyUI"). HF tags their repos ``finetune``;
#: they are the base itself, so they inherit like a quant (D2e, measured: all
#: 10 Comfy-Org rows of the live discovery store are repackages).
REPACKAGE_PUBLISHERS = frozenset({"comfy-org"})


def evidence_from_hf(data: dict) -> ModeEvidence:
    """HF model record (list or detail endpoint) → evidence. Keeps ALL tags."""
    repo_id = data.get("id") or data.get("modelId") or ""
    tags = [str(t) for t in (data.get("tags") or []) if t]
    card = data.get("cardData") or {}
    bases: list[str] = []
    raw = card.get("base_model")
    for b in (raw if isinstance(raw, list) else [raw]):
        if isinstance(b, str) and b and b not in bases:
            bases.append(b)
    for t in tags:
        m = _BASE_TAG.match(t)
        if m and m.group(2) not in bases:
            bases.append(m.group(2))
    relation = None
    relations: dict[str, str] = {}
    for t in tags:
        m = _BASE_TAG.match(t)
        if m and m.group(1):
            relation = relation or m.group(1)
            relations.setdefault(m.group(2), m.group(1))
    if relation is None and {"lora", "ic-lora", "lycoris"} & {t.lower() for t in tags}:
        relation = "adapter"
    if repo_id.split("/")[0].lower() in REPACKAGE_PUBLISHERS and bases:
        relation = "repackage"
        relations = {b: "repackage" for b in bases}
    cfg = data.get("config") if isinstance(data.get("config"), dict) else {}
    gguf = data.get("gguf") if isinstance(data.get("gguf"), dict) else {}
    dclass = next((t.split(":", 1)[1] for t in tags if t.startswith("diffusers:")), None)
    if dclass is None and isinstance(cfg.get("diffusers"), dict):
        dclass = cfg["diffusers"].get("_class_name") or None
    return ModeEvidence(
        source="huggingface", repo_id=repo_id,
        name=repo_id.split("/")[-1] if repo_id else "",
        pipeline_tag=data.get("pipeline_tag") or None,
        tags=tags, base_models=bases,
        library_name=data.get("library_name") or None,
        gguf_arch=(str(gguf.get("architecture")).lower() if gguf.get("architecture")
                   else None),
        architectures=[str(a) for a in (cfg.get("architectures") or []) if a],
        diffusers_class=dclass, base_relation=relation, base_relations=relations)


def evidence_from_civitai(data: dict, version: Optional[dict] = None) -> ModeEvidence:
    version = version or (data.get("modelVersions") or [{}])[0]
    return ModeEvidence(
        source="civitai", repo_id=str(data.get("id") or ""),
        name=data.get("name") or "",
        tags=[str(t) for t in (data.get("tags") or []) if isinstance(t, str)],
        civitai_base_model=version.get("baseModel") or None,
        civitai_type=data.get("type") or None,
        variant_name=version.get("name") or None,
        civitai_showcase=_showcase(version))


def _showcase(version: dict) -> Optional[str]:
    """"video" / "image": what most of a Civitai version's showcase items are."""
    kinds = [str(i.get("type") or "").lower() for i in version.get("images") or []
             if isinstance(i, dict)]
    kinds = [k for k in kinds if k in ("image", "video")]
    if not kinds:
        return None
    return "video" if kinds.count("video") * 2 > len(kinds) else "image"


# --- rung 1: ComfyUI templates ----------------------------------------------

def _iter_templates(index: Any):
    """Yield templates from the index's real shape (list of categories, each
    with ``templates``) or from a bare list of templates."""
    if isinstance(index, dict):
        index = index.get("index") or index.get("templates") or []
    for item in index or []:
        if isinstance(item, dict) and isinstance(item.get("templates"), list):
            yield from (t for t in item["templates"] if isinstance(t, dict))
        elif isinstance(item, dict) and "name" in item:
            yield item


def _template_local(t: dict) -> bool:
    """A cloud-API template proves nothing about open weights."""
    if t.get("openSource") is False:
        return False
    return "API" not in (t.get("tags") or [])


def template_inputs(t: dict) -> set[str]:
    """Media types a template LOADS (``io.inputs[].mediaType``)."""
    return {x.get("mediaType") for x in ((t.get("io") or {}).get("inputs") or [])
            if isinstance(x, dict) and x.get("mediaType")}


def template_tag_modes(t: dict) -> list[tuple[str, tuple[str, ...]]]:
    """``[(tag, mode ids)]`` for one template. "Audio to Video" is resolved
    against the template's ``io``: picture + sound in = an avatar (s2v-avatar),
    else a2v. The one place this rule lives (rung 1 and the chain graph)."""
    io_in = template_inputs(t)
    out = []
    for tag in t.get("tags") or []:
        if tag == "Audio to Video":
            ids = ("s2v-avatar",) if {"image", "audio"} <= io_in else ("a2v",)
        else:
            ids = M.COMFY_TEMPLATE_TAGS.get(tag, ())
        out.append((tag, tuple(ids)))
    return out


#: ComfyUI model directories that hold the model a workflow GENERATES with.
#: (``properties.models[].directory`` of the template's nodes.)
GENERATOR_DIRS = frozenset({"diffusion_models", "checkpoints", "unet", "unet_gguf"})

#: Directories of PARTS another model needs: never the subject of the
#: template's task. Any directory in neither set (background_removal,
#: upscale_models, geometry_estimation, frame_interpolation, detection …) is a
#: TASK directory: primary in a utility template that has no generator,
#: helper next to one.
COMPONENT_DIRS = frozenset({
    "text_encoders", "clip", "clip_vision", "vae", "vae_approx", "loras", "lora",
    "controlnet", "model_patches", "latent_upscale_models", "audio_encoders",
    "embeddings", "style_models", "optical_flow", "ipadapter", "hypernetworks",
    "gligen", "photomaker", "tokenizers",
})

ROLE_PRIMARY, ROLE_HELPER = "primary", "helper"


def template_model_roles(models: list[dict]) -> dict[str, str]:
    """``{normalised repo name: primary | helper}`` for one template's files
    (``feeds.extract_template_models`` rows: name, directory, repo_id).

    The ROLE comes from the ComfyUI directory a node loads the file from: a
    file under ``diffusion_models`` / ``checkpoints`` is the generator the
    template's tags describe; a VAE, text encoder, background remover in the
    same workflow is a helper. A repo with any primary file is primary (a
    repackage repo ships the generator and its VAE side by side)."""
    files = [m for m in models or [] if isinstance(m, dict) and m.get("repo_id")]
    dirs = {str(m.get("directory") or "") for m in files}
    has_gen = bool(dirs & GENERATOR_DIRS)
    roles: dict[str, str] = {}
    for m in files:
        d = str(m.get("directory") or "")
        primary = (d in GENERATOR_DIRS) if has_gen else (d not in COMPONENT_DIRS and d != "")
        key = _norm(str(m["repo_id"]).split("/", 1)[-1])
        if not key:
            continue
        if primary:
            roles[key] = ROLE_PRIMARY
        else:
            roles.setdefault(key, ROLE_HELPER)
    return roles


@dataclass
class TemplateMatch:
    """Rung-1 outcome for one model across the whole index."""

    claims: list[ModeClaim] = field(default_factory=list)   # it IS the generator
    shared: list[ModeClaim] = field(default_factory=list)   # confirms, never adds
    helper_of: list[str] = field(default_factory=list)      # loaded as a part


def _other_named_models(t: dict, keys: set[str]) -> int:
    """Index ``models`` names that are another MODEL (a version-bearing name,
    not a vendor word like 'Lightricks' or 'Wan'), besides this one."""
    n = 0
    for m in t.get("models") or []:
        k = _norm(m)
        if not k or k in keys or not re.search(r"\d", str(m)):
            continue
        if any(k.startswith(x) or x.startswith(k) for x in keys):
            continue
        n += 1
    return n


def template_matches(ev: ModeEvidence, index: Any) -> TemplateMatch:
    """Rung 1 with ROLES (D2d). A template's tags describe what its GENERATOR
    does; a model gets them only as that generator.

    * the template's files (``model_roles``, from the per-template JSON the
      feed stores) name the model under a generator directory, and it is the
      ONLY generator → claim at 0.90;
    * it is one of several generators (Z-Image + Wan2.2 in one app template;
      SDXL then SVD) → the claim is SHARED: it confirms a mode other evidence
      gives, never adds one;
    * its files sit in a helper directory (BiRefNet in a 3D template, an LLM
      under text_encoders) → no claim; the template is recorded in
      ``helper_of``;
    * the index merely NAMES it and the files do not (SAM3 in a VACE
      inpainting template) → shared, like several generators;
    * no per-template JSON yet → the index alone: sole named model → claim,
      else shared.
    """
    out = TemplateMatch()
    if not index:
        return out
    keys = {_norm(ev.name), _norm(ev.repo_id.split("/")[-1])} - {""}
    if not keys:
        return out
    seen: set[tuple[str, str]] = set()
    for t in _iter_templates(index):
        if not _template_local(t):
            continue
        if not keys & {_norm(m) for m in (t.get("models") or [])}:
            continue
        name = t.get("name")
        roles = t.get("model_roles")
        if isinstance(roles, dict) and roles:
            mine = {roles[k] for k in keys if k in roles}
            primaries = [k for k, r in roles.items() if r == ROLE_PRIMARY]
            if ROLE_PRIMARY in mine:
                bucket = "claims" if len(primaries) == 1 else "shared"
            elif ROLE_HELPER in mine:
                if name and name not in out.helper_of:
                    out.helper_of.append(name)
                continue
            else:
                bucket = "shared"
        else:
            bucket = "claims" if _other_named_models(t, keys) == 0 else "shared"
        for tag, ids in template_tag_modes(t):
            for mid in ids:
                if (mid, name) in seen:
                    continue
                seen.add((mid, name))
                note = f"tag '{tag}'" + ("" if bucket == "claims" else
                                         " (shared template — confirms only)")
                getattr(out, bucket).append(ModeClaim(
                    mid, f"comfy-template:{name}", 1, CONF_TEMPLATE, note))
    return out


def rung1_comfy_templates(ev: ModeEvidence, index: Any) -> list[ModeClaim]:
    """Claims from the ComfyUI ``workflow_templates`` index where the model is
    the template's sole generator (see :func:`template_matches`).

    Match = a template's ``models`` entry equals the model's name after
    normalisation (``MiniMax H3`` == ``MiniMax-H3``). Exact only: ``Wan2.2``
    must not match ``Wan2.2-S2V-14B`` — prefix matching would hand an i2v
    template to an avatar model.
    """
    return template_matches(ev, index).claims


# --- rung 2: Civitai baseModel ----------------------------------------------

#: (pattern over lower-cased baseModel, mode ids). Specific before generic;
#: every matching row contributes. Strings verified against Civitai /enums
#: (research 37c556ab §0: "Wan Video 2.2 I2V-A14B", "LTXV 2.5", "ACE Audio").
_CIVITAI_BASE_RULES: tuple[tuple[re.Pattern, tuple[str, ...]], ...] = tuple(
    (re.compile(p), ids) for p, ids in (
        (r"\bs2v\b", ("s2v-avatar",)),
        (r"\bti2v\b", ("t2v", "i2v")),
        (r"\bflf2v\b", ("flf2v",)),
        (r"(?<!t)\bi2v\b", ("i2v",)),
        (r"\bt2v\b", ("t2v",)),
        (r"\bltxv?\b", ("t2v", "i2v")),
        (r"\bsvd\b|stable video", ("i2v",)),
        (r"hunyuan video|\bmochi\b|cogvideo|animatediff", ("t2v",)),
        (r"kontext|\bedit\b", ("i2i-edit",)),
        (r"ace audio|ace.?step|stable audio", ("t2m-music",)),
        (r"hunyuan ?3d|trellis", ("i23d",)),
    ))

#: Image families: a plain checkpoint over one of these is text→picture.
_CIVITAI_IMAGE_FAMILIES = re.compile(
    r"\bsd ?1\.|\bsdxl\b|\bpony\b|illustrious|noobai|\bflux|\bsd ?3|"
    r"qwen|z-?image|hidream|chroma|\bkrea|auraflow|kolors|lumina|pixart|"
    r"playground|hunyuan 1|imagen|\bsana\b")

_CIVITAI_VIDEO_FAMILY = re.compile(r"wan video|hunyuan video|\bltxv?\b|mochi|cogvideo")

#: Civitai types that are components, not models with a mode of their own.
_CIVITAI_COMPONENT_TYPES = {"VAE", "TextualInversion", "Controlnet", "Poses",
                            "Wildcards", "Workflows", "Other"}


def rung2_civitai(ev: ModeEvidence) -> list[ModeClaim]:
    ctype = ev.civitai_type or ""
    if ctype == "Upscaler":
        return [ModeClaim("upscale", "civitai-type:Upscaler", 2, CONF_CIVITAI,
                          "type 'Upscaler'")]
    if ctype in _CIVITAI_COMPONENT_TYPES:
        return []
    base = (ev.civitai_base_model or "").lower()
    if not base:
        return []
    note = f"baseModel '{ev.civitai_base_model}'" + (
        f" ({ctype} over it)" if ctype in ("LORA", "LoCon", "DoRA") else "")
    ids: list[str] = []
    for pat, mids in _CIVITAI_BASE_RULES:
        if pat.search(base):
            ids.extend(m for m in mids if m not in ids)
    if not ids and _CIVITAI_VIDEO_FAMILY.search(base):
        ids = ["t2v"]  # a video family string with no variant marker
    if not ids and _CIVITAI_IMAGE_FAMILIES.search(base):
        ids = ["t2i"]
    if not ids and ev.civitai_showcase:
        # a base no rule above names (a family newer than these lists): what
        # its uploader shows it making. MEASURED 2026-10-28 on 200 Civitai
        # uploads: "MiniMax H3" showcased video 27 of 28, every image base
        # image 98 % — while the lists above filed MiniMax H3 under nothing.
        medium = ev.civitai_showcase
        return [ModeClaim("t2v" if medium == "video" else "t2i",
                          f"civitai-showcase:{medium}", 2, CONF_CIVITAI,
                          f"{note}; its showcase is {medium}s")]
    return [ModeClaim(m, f"civitai-base:{ev.civitai_base_model}", 2,
                      CONF_CIVITAI, note) for m in ids]


# --- rung 3: HF pipeline_tag + tags + synonyms + base inheritance ------------

_NON_TASK_PREFIXES = ("base_model:", "license:", "arxiv:", "region:", "dataset:",
                      "doi:", "deploy:", "endpoints_compatible", "autotrain",
                      "diffusers:")

CONF_PIPELINE_CLASS = 0.85

#: diffusers pipeline ``_class_name`` → mode ids. The class is the code that
#: runs the model, so it outranks a free tag. Read from ``model_index.json``
#: on disk (installed units) and from the ``diffusers:<Class>`` tag HF adds to
#: every diffusers repo (candidates).
PIPELINE_CLASS_MODES: dict[str, tuple[str, ...]] = {
    "QwenImagePipeline": ("t2i",),
    "QwenImageEditPipeline": ("i2i-edit",),
    "QwenImageEditPlusPipeline": ("i2i-edit",),
    "FluxPipeline": ("t2i",),
    "FluxFillPipeline": ("inpaint",),
    "FluxKontextPipeline": ("i2i-edit",),
    "StableDiffusionPipeline": ("t2i",),
    "StableDiffusionXLPipeline": ("t2i",),
    "StableDiffusion3Pipeline": ("t2i",),
    "StableDiffusionInpaintPipeline": ("inpaint",),
    "StableDiffusionXLInpaintPipeline": ("inpaint",),
    "StableDiffusionInstructPix2PixPipeline": ("i2i-edit",),
    "StableDiffusionUpscalePipeline": ("upscale",),
    "PixArtSigmaPipeline": ("t2i",),
    "SanaPipeline": ("t2i",),
    "HiDreamImagePipeline": ("t2i",),
    "Lumina2Pipeline": ("t2i",),
    "IFPipeline": ("t2i",),
    "ZImagePipeline": ("t2i",),
    "WanPipeline": ("t2v",),
    "WanImageToVideoPipeline": ("i2v",),
    "WanVACEPipeline": ("v2v",),
    "LTXPipeline": ("t2v",),
    "LTXImageToVideoPipeline": ("i2v",),
    "LTXConditionPipeline": ("t2v", "i2v"),
    "HunyuanVideoPipeline": ("t2v",),
    "HunyuanVideoImageToVideoPipeline": ("i2v",),
    "CogVideoXPipeline": ("t2v",),
    "CogVideoXImageToVideoPipeline": ("i2v",),
    "StableVideoDiffusionPipeline": ("i2v",),
    "StableAudioPipeline": ("t2a",),
    "AudioLDM2Pipeline": ("t2a",),
    "MusicLDMPipeline": ("t2m-music",),
    "ShapEPipeline": ("t23d",),
    "ShapEImg2ImgPipeline": ("i23d",),
}

#: Outputs no language-model architecture makes from a tag alone.
_VISUAL_OUTPUTS = frozenset({"image", "video", "audio+video", "3d", "mask", "depth"})
#: Pipelines a language model is honestly filed under.
_LLM_PIPELINES = frozenset({None, "text-generation", "text2text-generation",
                            "image-text-to-text"})
_LLM_ARCH_PREFIX = re.compile(
    r"^(llama|qwen|gemma|mistral|mixtral|phi|deepseek|glm|granite|olmo|falcon|"
    r"internlm|minicpm|exaone|nemotron|command|cohere|starcoder|smollm|ernie|"
    r"hunyuan-moe|gpt)")


def _tag_words(tag: str) -> set[str]:
    return {w for w in re.split(r"[-_\s/]+", tag.lower()) if w}


def is_analysis(ev: ModeEvidence) -> bool:
    """The model's own task is to analyse (classify, detect, transcribe,
    embed, understand) — so the media its tags MENTION are its subject, not
    its output. A song detector is tagged ``song``."""
    if (ev.pipeline_tag or "") in M.ANALYSIS_PIPELINES:
        return True
    return any(_tag_words(str(t)) & M.ANALYSIS_TAG_WORDS for t in ev.tags)


def is_llm_family(ev: ModeEvidence, base_modes: Optional[Iterable[str]] = None) -> bool:
    """A language-model architecture filed as one: a GGUF LLM architecture or a
    ``*ForCausalLM`` class, with a text pipeline (or none). A video model whose
    GGUF holds its text encoder is not one — its pipeline says video.

    D2e: the base chain counts too — the live feed stores no config, and a
    GGUF of a chat model (Phi-3-song-lyrics) carries only its tags and a base
    whose own modes are text / picture-understanding."""
    if ev.pipeline_tag not in _LLM_PIPELINES:
        return False
    arch = (ev.gguf_arch or "").lower()
    if arch and (arch in _GGUF_LLM_ARCHS or _LLM_ARCH_PREFIX.match(arch)):
        return True
    if any(str(a).endswith("ForCausalLM") for a in ev.architectures):
        return True
    #: HF adds ``conversational`` to chat models (a chat template) — the
    #: one LLM marker the stored evidence keeps when config / gguf are absent.
    if "conversational" in {str(t).lower() for t in ev.tags}:
        return True
    bm = set(base_modes or ())
    return bool(bm) and bm <= _LLM_MODES


#: Modes a language model's base chain may have without making it anything else.
_LLM_MODES = frozenset({"text", "vlm"})

#: ``config.architectures`` → modes, for repos with no diffusers class (D2e).
#: The class is the code that runs the model, like a diffusers pipeline class.
ARCH_MODES: tuple[tuple[re.Pattern, tuple[str, ...]], ...] = tuple(
    (re.compile(p), ids) for p, ids in (
        (r"^Musicgen(Melody)?ForConditionalGeneration$", ("t2m-music",)),
        (r"^WhisperForConditionalGeneration$", ("stt",)),
        (r"ForDepthEstimation$", ("depth",)),
    ))


def arch_modes(ev: ModeEvidence) -> tuple[str, Optional[tuple[str, ...]]]:
    for a in ev.architectures:
        for pat, ids in ARCH_MODES:
            if pat.search(str(a)):
                return str(a), ids
    return "", None


def _speaker_analyser(ev: ModeEvidence) -> bool:
    """Tags say it tells WHO speaks (diarization, VAD), none says it writes
    down WHAT is said — the uploader's ASR pipeline_tag notwithstanding."""
    tags = {str(t).lower() for t in ev.tags} - {"automatic-speech-recognition"}
    words = set().union(*(_tag_words(t) | {t} for t in tags)) if tags else set()
    speaker = any(any(w in t for w in M.SPEAKER_ANALYSIS_WORDS) for t in tags)
    transcribes = bool(words & M.TRANSCRIPTION_WORDS) or any(
        w in t for t in tags for w in M.TRANSCRIPTION_WORDS if "-" in w)
    return speaker and not transcribes


def consistency_filter(ev: ModeEvidence, claims: list[ModeClaim], *,
                       base_modes: Optional[Iterable[str]] = None
                       ) -> tuple[list[ModeClaim], list[dict]]:
    """Drop rung-3 claims that contradict what the model IS (D2d, D2e). Pure.

    1. **subject, not job** — a SUBJECT synonym (music, song, sfx …) of a model
       whose own task is analysis: the sonics song detector, MERT, a music
       transcriber. With an analysis pipeline_tag every synonym is a subject.
       D2e: also when the pipeline_tag names any job that does not make sound
       from text alone (text-to-audio / text-to-speech keep them) (a lyrics TRANSCRIBER is tagged ``song``; a singing VOICE
       CONVERTER ``singing``).
    2. **backbone tag** — ``text-generation`` / ``feature-extraction`` /
       ``image-text-to-text`` as a FREE tag when the pipeline_tag names another
       job (a TTS on an LLM, an ASR with an encoder, a VL embedder).
    3. **architecture** — a language-model architecture (GGUF arch,
       ``*ForCausalLM``, or — D2e — a base chain that is only a language
       model) claims no picture, video or 3D mode from a tag, a synonym or a
       base model, and no sound from a synonym or a base.
    4. **pipeline class** — with a known diffusers class (or, D2e, a known
       ``config.architectures`` class), a tag claiming a different OUTPUT
       medium than the class produces is dropped.
    5. **speaker analyser** (D2e) — diarization / VAD tags without any
       transcription word: the ASR pipeline_tag does not make it speech→text.
    """
    keep: list[ModeClaim] = []
    rejected: list[dict] = []
    analysis = is_analysis(ev)
    analysis_pipe = (ev.pipeline_tag or "") in M.ANALYSIS_PIPELINES
    llm = is_llm_family(ev, base_modes)
    pipe_modes = set(M.HF_TASK_TAGS.get(ev.pipeline_tag or "", ()))
    sound_from_text = any(M.MODES[m].output == "audio" and set(M.MODES[m].inputs) <= {"text"}
                          for m in pipe_modes)
    cls_modes = PIPELINE_CLASS_MODES.get(ev.diffusers_class or "", ())
    cls_src = f"hf-diffusers:{ev.diffusers_class}"
    if not cls_modes:
        a, ids = arch_modes(ev)
        cls_modes, cls_src = (ids or ()), f"hf-arch:{a}"
    cls_out = set().union(*(M.output_media(m) for m in cls_modes)) if cls_modes else set()
    speaker = _speaker_analyser(ev)
    #: an own TASK (pipeline / class / task tag) that makes sound — then the
    #: model is not "only a language model" even on an LLM base (a TTS).
    sound_task = any(M.MODES[c.mode].output == "audio" for c in claims
                     if not c.source.startswith("hf-base:") and c.evidence != "synonym map")
    for c in claims:
        src = c.source
        tag = src.split(":", 1)[1] if ":" in src else ""
        is_syn = src.startswith("hf-tag:") and c.evidence == "synonym map"
        is_tag = src.startswith("hf-tag:") and not is_syn
        is_base = src.startswith("hf-base:")
        is_free = is_syn or is_tag or is_base
        out = M.MODES[c.mode].output
        why = None
        if is_syn and (analysis_pipe or (analysis and tag in M.SUBJECT_SYNONYMS)):
            why = "subject of an analysis model, not its output"
        elif is_syn and tag in M.SUBJECT_SYNONYMS and ev.pipeline_tag \
                and not sound_from_text:
            why = f"subject of its '{ev.pipeline_tag}' task, not a second job"
        elif is_tag and tag in M.BACKBONE_TAGS and ev.pipeline_tag \
                and c.mode not in pipe_modes:
            why = f"backbone tag; pipeline_tag is '{ev.pipeline_tag}'"
        elif llm and is_free and out in _VISUAL_OUTPUTS:
            why = "language-model architecture; a tag cannot make it visual"
        elif llm and (is_syn or is_base) and out not in ("text", "embedding") \
                and not sound_task:
            why = "language-model architecture; a synonym or base cannot make it sound"
        elif cls_out and is_free and src != cls_src \
                and not (M.output_media(c.mode) & cls_out):
            why = f"{cls_src.split(':', 1)[0][3:]} class {cls_src.split(':', 1)[1]} outputs {sorted(cls_out)}"
        elif speaker and c.mode == "stt" and src.startswith(("hf-pipeline:", "hf-tag:")):
            why = "speaker diarization / voice activity: tells who speaks, not what"
        if why:
            rejected.append({"mode": c.mode, "source": src, "rule": why})
        else:
            keep.append(c)
    return keep, rejected


#: Tag words that name a model's medium when its pipeline does not.
_MEDIUM_WORDS = {
    "video": frozenset({"video", "ltx", "ltxv", "wan", "minimax-h3", "hunyuanvideo"}),
    "audio": frozenset({"audio", "speech", "singing", "svc", "voice", "music", "tts"}),
}


def model_medium(ev: ModeEvidence, claims: Iterable[ModeClaim],
                 base_modes: Iterable[str] = ()) -> Optional[str]:
    """The medium a model works in, from what it SAYS it does (pipeline,
    class, task tags, medium-specific synonyms), its base, then its tag words.
    ``image`` wins when present: a medium-free word on a picture model means
    the picture job. None = no medium evidence at all."""
    media: set[str] = set()
    for c in claims:
        media |= M.output_media(c.mode)
    for m in base_modes or ():
        media |= M.output_media(m)
    if "image" in media:
        return "image"
    if "video" in media:
        return "video"
    if media & {"audio", "text", "3d", "embedding", "depth"}:
        return sorted(media & {"audio", "text", "3d", "embedding", "depth"})[0]
    words: set[str] = set()
    for t in ev.tags:
        words |= _tag_words(str(t)) | {str(t).lower()}
    words |= {str(ev.library_name or "").lower()}
    for medium in ("video", "audio"):
        if words & _MEDIUM_WORDS[medium]:
            return medium
    return None


def rung3_hf(ev: ModeEvidence,
             base_lookup: Optional[Callable[[str], Any]] = None,
             rejected: Optional[list] = None) -> list[ModeClaim]:
    """pipeline_tag, the diffusers / architecture class, every task-shaped
    tag, the synonym map, then the base — filtered by
    :func:`consistency_filter`.

    D2e rules on top of D2d:

    * **medium-free words** (``super-resolution``, ``inpainting`` …) take the
      model's medium (:func:`model_medium`): a video model's
      ``super-resolution`` is video-upscale, a voice converter's is nothing.
    * **joint audio+video** — a model that itself claims one synchronised
      audio+video output does not get ``t2a`` / ``a2a`` from free tags.
    * **inheritance** — a QUANT (``base_model:quantized:``) inherits its
      base's modes; any other relation (finetune, merge, adapter, a base the
      card names without a relation) inherits only when the model states no
      task of its own. A LoRA's own claims must stay in its base's output
      medium: a LoRA never adds a medium its base cannot make."""
    best: dict[str, ModeClaim] = {}
    deferred: list[tuple[str, str]] = []   # (tag, picture mode) — medium-free words
    rej: list[dict] = []

    def add(c: ModeClaim) -> None:
        cur = best.get(c.mode)
        if cur is None or c.confidence > cur.confidence:
            best[c.mode] = c

    if ev.pipeline_tag:
        for mid in M.HF_TASK_TAGS.get(ev.pipeline_tag, ()):
            add(ModeClaim(mid, f"hf-pipeline:{ev.pipeline_tag}", 3,
                          CONF_HF_PIPELINE, "pipeline_tag"))
    for mid in PIPELINE_CLASS_MODES.get(ev.diffusers_class or "", ()):
        add(ModeClaim(mid, f"hf-diffusers:{ev.diffusers_class}", 3,
                      CONF_PIPELINE_CLASS, "diffusers pipeline class"))
    if not ev.diffusers_class:
        arch, ids = arch_modes(ev)
        for mid in ids or ():
            add(ModeClaim(mid, f"hf-arch:{arch}", 3, CONF_PIPELINE_CLASS,
                          "config.architectures class"))
    for raw in ev.tags:
        t = str(raw).strip().lower()
        if not t or t.startswith(_NON_TASK_PREFIXES):
            continue
        for mid in M.HF_TASK_TAGS.get(t, ()):
            add(ModeClaim(mid, f"hf-tag:{t}", 3, CONF_HF_TAG, "tags[]"))
        for mid in M.HF_SYNONYMS.get(t, ()):
            if t in M.MEDIUM_FREE_SYNONYMS:
                deferred.append((t, mid))
            else:
                add(ModeClaim(mid, f"hf-tag:{t}", 3, CONF_SYNONYM, "synonym map"))

    # the bases, looked up once: the LLM rule and the medium read them too
    bases: list[tuple[str, Optional[list[str]]]] = []
    if base_lookup is not None:
        for base in ev.base_models:
            try:
                got = base_lookup(base)
            except Exception:
                got = None
            if isinstance(got, Classification):
                got = got.modes
            bases.append((base, M.ordered(got) if got is not None else None))
    known_base_modes = [m for _, ms in bases for m in (ms or [])]

    own, r = consistency_filter(ev, list(best.values()), base_modes=known_base_modes)
    rej += r

    # medium-free words → the model's medium
    if deferred:
        medium = model_medium(ev, own, known_base_modes)
        have = {c.mode for c in own}
        for t, mid in deferred:
            target: Optional[str] = mid
            if medium not in (None, "image"):
                target = M.MEDIUM_VARIANTS.get(medium, {}).get(mid)
            if target is None:
                rej.append({"mode": mid, "source": f"hf-tag:{t}",
                            "rule": f"'{t}' on a {medium} model is not a picture job"})
                continue
            if target in have:
                continue
            c = ModeClaim(target, f"hf-tag:{t}", 3, CONF_SYNONYM,
                          "synonym map" + ("" if target == mid else f" ({medium} model)"))
            kept, r2 = consistency_filter(ev, [c], base_modes=known_base_modes)
            rej += r2
            own += kept
            have |= {k.mode for k in kept}

    # joint audio+video: sound-only tags are a by-product, not a job
    if any(M.MODES[c.mode].output == "audio+video" for c in own):
        joint = [c for c in own if c.mode in M.JOINT_AV_SUBMODES
                 and c.source.startswith("hf-tag:")]
        for c in joint:
            rej.append({"mode": c.mode, "source": c.source,
                        "rule": "joint audio+video generator; sound alone is not its product"})
        own = [c for c in own if c not in joint]

    # a LoRA stays in its base's output medium
    if own and bases and _is_adapter(ev):
        base_media = set().union(*(M.output_media(m) for m in known_base_modes)) \
            if known_base_modes else set()
        if base_media:
            out = []
            for c in own:
                if M.output_media(c.mode) & base_media:
                    out.append(c)
                else:
                    rej.append({"mode": c.mode, "source": c.source,
                                "rule": "a LoRA cannot add an output medium its base cannot make"})
            own = out

    out = list(own)
    have = {c.mode for c in own}
    inherited_claims: list[ModeClaim] = []
    for base, modes in bases:
        rel = ev.base_relations.get(base)
        if own and rel not in _INHERITS_FULLY:
            if modes:
                rej.extend({"mode": m, "source": f"hf-base:{base}",
                            "rule": f"{rel or 'unstated'} relation and a task of its own; "
                                    "only a quant inherits"}
                           for m in modes if m not in have)
            continue
        for mid in modes or []:
            if mid in have:
                continue
            c = ModeClaim(mid, f"hf-base:{base}", 3, CONF_INHERITED,
                          "inherited from base_model")
            have.add(mid)
            inherited_claims.append(c)
    kept, r2 = consistency_filter(ev, inherited_claims, base_modes=known_base_modes)
    out.extend(kept)
    rej += r2
    if rejected is not None:
        rejected.extend(rej)
    return out


#: Relations whose repo IS its base in other packaging.
_INHERITS_FULLY = frozenset({"quantized", "repackage"})


def _is_adapter(ev: ModeEvidence) -> bool:
    return ev.base_relation == "adapter" or "adapter" in ev.base_relations.values()



# --- rung 4: header fingerprint ----------------------------------------------

_GGUF_LLM_ARCHS = {
    "llama", "llama4", "qwen", "qwen2", "qwen2moe", "qwen3", "qwen3moe", "qwen3next",
    "gemma", "gemma2", "gemma3", "gemma3n", "mistral", "mistral3", "phi2", "phi3",
    "phimoe", "deepseek", "deepseek2", "command-r", "cohere2", "granite",
    "granitemoe", "granitehybrid", "olmo", "olmo2", "olmoe", "glm4", "glm4moe",
    "chatglm", "internlm2", "starcoder2", "falcon", "falcon-h1", "gptneox", "gpt2",
    "mamba", "mamba2", "rwkv6", "rwkv7", "exaone", "exaone4", "minicpm", "minicpm3",
    "nemotron", "nemotron_h", "gpt-oss", "smollm3", "hunyuan-moe", "ernie4_5",
    "ernie4_5-moe", "seed_oss", "apertus", "lfm2",
}
_GGUF_EMBED_ARCHS = {"bert", "nomic-bert", "nomic-bert-moe", "jina-bert-v2",
                     "jina-bert-v3", "modern-bert", "neo-bert"}
#: ComfyUI-GGUF (city96) writes the diffusion family as the architecture.
#: Video families that ship as several variants (wan: t2v/i2v/s2v) are
#: deliberately absent — the header alone cannot tell which.
_GGUF_DIFFUSION_ARCHS = {
    "flux": ("t2i",), "sd1": ("t2i",), "sdxl": ("t2i",), "sd3": ("t2i",),
    "aura": ("t2i",), "hidream": ("t2i",), "qwen_image": ("t2i",),
    "lumina2": ("t2i",), "chroma": ("t2i",), "hyvid": ("t2v",),
    "ltxv": ("t2v", "i2v"),
}


def read_header(path: str) -> Optional[dict]:
    """Header-only read for rung 4 — never a tensor.

    GGUF via :mod:`gguf_header` → ``{"format": "gguf", "kv": {...}}``.
    Safetensors → ``{"format": "safetensors", "metadata": {...},
    "tensors": {name: shape}}`` from the JSON header alone (O_NOATIME,
    bounded like :func:`identity.read_safetensors_header`). None when the
    file is neither or cannot be read."""
    low = str(path).lower()
    if low.endswith(".gguf"):
        from .gguf_header import read_kv

        kv = read_kv(path)
        return {"format": "gguf", "kv": kv} if kv else None
    if low.endswith(".safetensors"):
        return _read_safetensors_tensors(path)
    return None


def _read_safetensors_tensors(path: str) -> Optional[dict]:
    import struct

    from .identity import MAX_SAFETENSORS_HEADER
    from .noatime import open_noatime

    try:
        with open_noatime(path) as fh:
            first = fh.read(8)
            if len(first) < 8:
                return None
            (n,) = struct.unpack("<Q", first)
            if n <= 1 or n > MAX_SAFETENSORS_HEADER:
                return None
            hdr = json.loads(fh.read(n))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    if not isinstance(hdr, dict):
        return None
    meta = hdr.pop("__metadata__", None)
    tensors = {k: list(v.get("shape") or ()) for k, v in hdr.items()
               if isinstance(v, dict)}
    return {"format": "safetensors",
            "metadata": meta if isinstance(meta, dict) else {},
            "tensors": tensors}


#: Wrapper prefixes a checkpoint may put in front of the network's own names
#: (ComfyUI full checkpoints, diffusers-in-comfy saves). Stripped before the
#: rules look, so one rule covers every packaging of the same network.
_ST_PREFIXES = ("model.diffusion_model.", "diffusion_model.", "model.")

#: Adapter tensors: a file made of these is a LoRA / LyCORIS — a PART that
#: modifies a model, never a model with a mode of its own.
_ADAPTER_MARKERS = ("lora_A", "lora_B", "lora_down", "lora_up", ".lokr_",
                    ".hada_", "lora.down", "lora.up")


def safetensors_is_adapter(header: Optional[dict]) -> bool:
    """True when at least half of the tensors are adapter tensors (LoRA …)."""
    names = list(((header or {}).get("tensors") or {}).keys())
    if not names:
        return False
    hits = sum(1 for k in names if any(m in k for m in _ADAPTER_MARKERS))
    return hits * 2 >= len(names)


def _st_view(header: dict) -> dict[str, list]:
    out: dict[str, list] = {}
    for k, shape in (header.get("tensors") or {}).items():
        for p in _ST_PREFIXES:
            if k.startswith(p):
                k = k[len(p):]
                break
        out.setdefault(k, shape)
    return out


def _has(view: dict, *prefixes: str) -> bool:
    return all(any(k.startswith(p) for k in view) for p in prefixes)


def _in_ch(view: dict, key: str) -> Optional[int]:
    shape = view.get(key)
    return int(shape[1]) if isinstance(shape, list) and len(shape) > 1 else None


def _wan(view: dict) -> tuple[str, ...]:
    """Wan 2.x DiT: the patch embedding's input channels name the variant.
    16 = latent only (t2v) · 36 = latent + mask + picture (i2v) · 48 = the
    TI2V-5B latent (text or picture). Animate / VACE carry extra inputs the
    channel count does not describe, so they claim nothing here."""
    if _has(view, "pose_patch_embedding") or _has(view, "face_adapter") or \
            _has(view, "vace_blocks"):
        return ()
    return {16: ("t2v",), 36: ("i2v",), 48: ("t2v", "i2v")}.get(
        _in_ch(view, "patch_embedding.weight") or 0, ())


def _ltx(view: dict) -> tuple[str, ...]:
    """LTX-Video / LTX-2.x DiT. The audio+video generation ships audio
    branches and named cross-modal gates (``av_ca_a2v`` / ``av_ca_v2a``)."""
    ids = ["t2v", "i2v"]
    if _has(view, "audio_adaln_single"):
        ids += ["t2a-video", "i2a-video"]
    if _has(view, "av_ca_a2v_gate_adaln_single"):
        ids.append("a2v")
    if _has(view, "av_ca_v2a_gate_adaln_single"):
        ids.append("v2a")
    return tuple(ids)


def _unet_sd(view: dict) -> tuple[str, ...]:
    """SD 1.x / 2.x / XL UNet: input channels 4 = text→picture, 9 = inpaint,
    8 = instruct-edit (pix2pix). A VIDEO UNet (SVD: ``time_stack`` /
    ``time_mixer``) also has 8 channels and is not an editor — no claim."""
    if any("time_stack" in k or "time_mixer" in k for k in view):
        return ()
    return {4: ("t2i",), 9: ("inpaint",), 8: ("i2i-edit",)}.get(
        _in_ch(view, "input_blocks.0.0.weight") or 0, ())


#: (rule id, test over the prefix-stripped tensor view, mode ids or a function
#: of the view, confidence). FIRST matching rule wins — specific networks before the
#: families they extend (Wan S2V is a Wan DiT with an audio injector).
#: Deliberately absent: FLUX (Kontext edit and dev t2i share one tensor
#: layout, so the header cannot tell them apart) and any family whose
#: variants differ only in weights, not in tensor names or shapes.
_SAFETENSORS_RULES: tuple[tuple[str, Callable[[dict], bool], Any, float], ...] = (
    ("wan-s2v", lambda v: _has(v, "audio_injector.", "casual_audio_encoder.",
                               "patch_embedding."), ("s2v-avatar",), CONF_ST_NETWORK),
    ("hunyuan3d-dit", lambda v: _has(v, "conditioner.main_image_encoder.",
                                     "latent_in."), ("i23d",), CONF_ST_NETWORK),
    ("wan-dit", lambda v: _has(v, "patch_embedding.weight", "text_embedding.",
                               "time_projection.", "blocks.0."), _wan, CONF_ST_ARCH),
    ("ltx-dit", lambda v: _has(v, "patchify_proj.", "adaln_single.",
                               "transformer_blocks.0."), _ltx, CONF_ST_ARCH),
    ("sd-unet", lambda v: _has(v, "input_blocks.0.0.weight", "output_blocks.",
                               "middle_block."), _unet_sd, CONF_ST_ARCH),
)


def safetensors_fingerprint(header: dict) -> list[ModeClaim]:
    """Tensor-name rules over a safetensors header (ComfyUI
    ``detect_unet_config`` style). An adapter file or a header no rule knows
    claims nothing — the ladder stays honest instead of guessing."""
    if not header or safetensors_is_adapter(header):
        return []
    view = _st_view(header)
    if not view:
        return []
    for rule, test, out, conf in _SAFETENSORS_RULES:
        if not test(view):
            continue
        ids = out(view) if callable(out) else out
        what = ("network" if conf >= HIGH_CONFIDENCE else
                "architecture — the base network's modes; a fine-tune may repurpose it")
        return [ModeClaim(m, f"safetensors:{rule}", 4, conf, f"tensor names / shapes ({what})")
                for m in ids]
    return []


def published_gguf_header(ev: ModeEvidence) -> Optional[dict]:
    """The GGUF header the SOURCE read for us, as :func:`read_header` shapes one.

    The HF Hub parses a GGUF repo's header itself and publishes its
    ``general.architecture`` as ``gguf.architecture`` (``ModelInfo.gguf``;
    measured 2026-11-08 on a quant uploader's i1 repo with no pipeline_tag:
    ``mistral3``, read with no byte of the weights). It is the same evidence a
    local header read gives.

    Read only for a model whose source states NO task (no pipeline_tag): a
    video or picture repo's GGUF may be its text encoder, whose architecture
    is a language model's. None when there is a real header or nothing to read.
    """
    if ev.header is not None or not ev.gguf_arch or ev.pipeline_tag:
        return None
    return {"format": "gguf", "kv": {"general.architecture": ev.gguf_arch},
            "read_by": ev.source or "source"}


def rung4_header(ev: ModeEvidence) -> list[ModeClaim]:
    h = ev.header or published_gguf_header(ev) or {}
    if h.get("format") == "safetensors":
        return safetensors_fingerprint(h)
    if h.get("format") != "gguf":
        return []
    kv = h.get("kv") or {}
    arch = str(kv.get("general.architecture") or "").lower()
    if not arch:
        return []
    src = f"gguf-arch:{arch}"
    what = ("general.architecture" if not h.get("read_by")
            else f"general.architecture (read by {h['read_by']})")
    if arch in _GGUF_LLM_ARCHS:
        return [ModeClaim("text", src, 4, CONF_GGUF_LLM, what)]
    if arch in _GGUF_EMBED_ARCHS:
        return [ModeClaim("embed", src, 4, CONF_GGUF_LLM, what)]
    if arch == "whisper":
        return [ModeClaim("stt", src, 4, CONF_GGUF_LLM, what)]
    return [ModeClaim(m, src, 4, CONF_GGUF_DIFFUSION, what)
            for m in _GGUF_DIFFUSION_ARCHS.get(arch, ())]


#: HF's ``conversational`` tag: the repo's tokenizer carries a chat template.
#: Below every other rung — it is the last evidence, used only when the model
#: states nothing else.
CONF_CHAT_TEMPLATE = 0.60


def chat_template_claims(ev: ModeEvidence) -> list[ModeClaim]:
    """The last resort for a model that states NO task: HF tags a repo whose
    tokenizer has a chat template ``conversational`` — a chat model, text in
    and text out. Most quant uploads (GGUF re-packs) carry no pipeline_tag and
    this tag is all they say.

    Never when a pipeline_tag names a job (a TTS or an ASR on a language-model
    backbone is conversational too), and never from free user tags (Civitai)."""
    if ev.pipeline_tag or user_tags_need_the_name(ev):
        return []
    if "conversational" not in {str(t).lower() for t in ev.tags}:
        return []
    return [ModeClaim("text", "hf-tag:conversational", 3, CONF_CHAT_TEMPLATE,
                      "chat template; the model states no task")]


# --- rung 5: local-LLM card read (contract only, DISABLED) -------------------

@dataclass
class CardReadPolicy:
    """Budget + lease contract for rung 5.

    * ``enabled`` — False by default. D2 ships the contract, not the use.
    * ``daily_budget`` — card reads per calendar day (the reader counts).
    * ``lease_fn`` — returns a context manager holding a GPU-broker lease, or
      None when the broker says busy → the read is SKIPPED, never queued.
    * ``invoke_fn(prompt) -> str`` — the local model call, made only inside
      the lease. Output must be JSON ``{"modes": [{"id", "quote"}]}``; ids
      outside :data:`modes.MODES` and claims without a quote are discarded.
    """

    enabled: bool = False
    daily_budget: int = 0
    lease_fn: Optional[Callable[[], Any]] = None
    invoke_fn: Optional[Callable[[str], str]] = None


class CardReader:
    def __init__(self, policy: Optional[CardReadPolicy] = None):
        self.policy = policy or CardReadPolicy()
        self._day: Optional[date] = None
        self._used = 0
        self.skipped: list[str] = []   # reason per skipped read, for the cost line

    def _budget_left(self) -> int:
        today = date.today()
        if self._day != today:
            self._day, self._used = today, 0
        return max(0, int(self.policy.daily_budget) - self._used)

    def prompt(self, ev: ModeEvidence) -> str:
        return (
            "Classify which of these modes the model supports. Answer JSON "
            '{"modes":[{"id":"<mode id>","quote":"<exact sentence from the card>"}]}. '
            f"Allowed ids: {', '.join(M.mode_ids())}.\n\n"
            f"Model: {ev.repo_id or ev.name}\n\nCard:\n{(ev.card_text or '')[:6000]}")

    def read(self, ev: ModeEvidence) -> list[ModeClaim]:
        p = self.policy
        if not p.enabled:
            return []
        if not ev.card_text or p.invoke_fn is None or p.lease_fn is None:
            self.skipped.append("no card / not wired")
            return []
        if self._budget_left() <= 0:
            self.skipped.append("daily budget spent")
            return []
        lease = p.lease_fn()
        if lease is None:
            self.skipped.append("gpu busy")
            return []
        with lease:
            raw = p.invoke_fn(self.prompt(ev))
        self._used += 1
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            return []
        out: list[ModeClaim] = []
        for item in (data or {}).get("modes") or []:
            if not isinstance(item, dict):
                continue
            mid, quote = item.get("id"), str(item.get("quote") or "").strip()
            if mid in M.MODES and quote:
                out.append(ModeClaim(mid, "card-llm", 5, CONF_CARD_LLM, quote[:200]))
        return out


# --- the ladder ---------------------------------------------------------------

def user_tags_need_the_name(ev: ModeEvidence) -> bool:
    """The evidence's source tags are FREE user tags (``Source.free_user_tags``
    — Civitai's): one counts for a version only when the model or version name
    says the same word (:func:`_civitai_tag_named`)."""
    from .sources import adapter

    a = adapter(ev.source)
    return bool(a is not None and a.free_user_tags)


def _civitai_tag_named(ev: ModeEvidence, c: ModeClaim) -> bool:
    """A Civitai user tag counts for THIS version only when the model or the
    version name says it too ("MeinaHentai" tagged inpainting is not an
    inpainting checkpoint; "… Inpainting v2" is)."""
    tag = c.source.split(":", 1)[1] if ":" in c.source else ""
    names = _norm(f"{ev.name} {ev.variant_name or ''}")
    stem = _norm(tag)[:6]
    return bool(stem) and stem in names


def _origin(c: ModeClaim, ev: ModeEvidence) -> str:
    """Where a claim comes from: the model itself, or one base. A quant's or a
    single-model repackage's base IS the model, so its claims are "own"."""
    if not c.source.startswith("hf-base:"):
        return "own"
    base = c.source.split(":", 1)[1]
    rel = ev.base_relations.get(base) or ev.base_relation
    if rel == "quantized" or (rel in _INHERITS_FULLY and len(ev.base_models) == 1):
        return "own"
    return base


def _refine_per_origin(claims: list[ModeClaim], ev: ModeEvidence
                       ) -> tuple[list[str], dict[str, str]]:
    """:func:`modes.refined`, but a specific mode supersedes a generic one only
    when both come from the same ORIGIN (the model itself, or one base). A
    repackage that bundles Wan S2V next to Wan I2V keeps i2v: the avatar
    model refines its own i2v, not its sibling's (D2e)."""
    by_origin: dict[str, set[str]] = {}
    for c in claims:
        by_origin.setdefault(_origin(c, ev), set()).add(c.mode)
    present = M.ordered(c.mode for c in claims)
    dropped: dict[str, str] = {}
    for mode in present:
        origins = [o for o, ms in by_origin.items() if mode in ms]
        sup = None
        for o in origins:
            _, d = M.refined(by_origin[o])
            if mode not in d:
                sup = None
                break
            sup = sup or d[mode]
        if sup:
            dropped[mode] = sup
    return [m for m in present if m not in dropped], dropped


def classify(ev: ModeEvidence, *,
             templates_index: Any = None,
             base_lookup: Optional[Callable[[str], Any]] = None,
             card_reader: Optional[CardReader] = None) -> Classification:
    """Run the ladder. See the module docstring for the stop rule.

    D2d: rung 1 credits a template's tags only to its generator
    (:func:`template_matches`); a SHARED template claim survives only when
    another claim of this model names the same mode; rung 3 passes the
    consistency rules (:func:`consistency_filter`).

    D2e: a template is CORROBORATION, not origin. When the model (or its
    base, or its Civitai baseModel) declares any mode, a template
    claim survives only for a mode that NARROWS a declared one (no input and
    no output the declared job lacks: i2v → flf2v, i2v → t2v, i2i-edit →
    t2i; :func:`modes.narrows`). A template whose job needs a LoRA, a ControlNet
    or an editor prompt (LTX-2.3 "Lip Sync" via an ID-LoRA, Qwen-Image-2.1
    "Remove Background") no longer gives the generator that job. A model that
    declares nothing at all (a bare repackage) still gets its templates.
    Civitai user tags (rung 3 over Civitai evidence) count only when the
    model / version name says the same word."""
    tm = template_matches(ev, templates_index)
    r2 = rung2_civitai(ev)
    rejected: list[dict] = []
    r3 = rung3_hf(ev, base_lookup, rejected)
    if user_tags_need_the_name(ev) and r2:
        for c in [c for c in r3 if not _civitai_tag_named(ev, c)]:
            rejected.append({"mode": c.mode, "source": c.source,
                             "rule": "Civitai user tag; this version's name does not say it"})
            r3.remove(c)

    def high(cs):
        return any(c.confidence >= HIGH_CONFIDENCE for c in cs)

    declared = {c.mode for c in r2 + r3}
    r1: list[ModeClaim] = []
    for c in tm.claims:
        coarser = next((d for d in declared if d != c.mode and M.siblings(c.mode, d)
                        and M.MODES[c.mode].variant == "generic"
                        and M.MODES[d].variant != "generic"), None)
        if coarser:
            rejected.append({"mode": c.mode, "source": c.source,
                             "rule": f"template's generic word for the declared '{coarser}'"})
        elif not declared or any(M.narrows(c.mode, d) for d in declared):
            r1.append(c)
        else:
            rejected.append({"mode": c.mode, "source": c.source,
                             "rule": "template only corroborates; the model declares no such job"})
    if r1 or r2:
        confirmed = {c.mode for c in r1 + r2}
        one_base = len(ev.base_models) == 1
        dropped = [c for c in r3 if c.source.startswith("hf-base:")
                   and c.mode not in confirmed and not one_base]
        for c in dropped:
            rejected.append({"mode": c.mode, "source": c.source,
                             "rule": "inherited from one of several bases; no template / baseModel confirms it"})
        r3 = [c for c in r3 if c not in dropped]
    claims = r1 + r2 + r3

    if not high(claims):
        claims += rung4_header(ev)
    if not high(claims) and card_reader is not None:
        claims += card_reader.read(ev)
    if not claims:
        claims += chat_template_claims(ev)
    own = {c.mode for c in claims}
    for c in tm.shared:
        if c.mode in own:
            claims.append(c)
        else:
            rejected.append({"mode": c.mode, "source": c.source,
                             "rule": "shared template; no other evidence for this mode"})

    kept, dropped_ids = _refine_per_origin(claims, ev)
    kept_claims = sorted((c for c in claims if c.mode in kept),
                         key=lambda c: (kept.index(c.mode), c.rung, -c.confidence))
    hi = [c.rung for c in kept_claims if c.confidence >= HIGH_CONFIDENCE]
    rung = min(hi) if hi else (min(c.rung for c in kept_claims) if kept_claims else None)
    return Classification(modes=kept, claims=kept_claims, rung=rung,
                          refined_away=dropped_ids, helper_of=list(tm.helper_of),
                          rejected=rejected)


__all__ = [
    "HIGH_CONFIDENCE", "ModeClaim", "ModeEvidence", "Classification",
    "evidence_from_hf", "evidence_from_civitai", "user_tags_need_the_name",
    "GENERATOR_DIRS", "COMPONENT_DIRS", "template_model_roles", "TemplateMatch",
    "template_matches", "PIPELINE_CLASS_MODES", "consistency_filter",
    "is_analysis", "is_llm_family", "ARCH_MODES", "arch_modes", "model_medium",
    "rung1_comfy_templates", "rung2_civitai", "rung3_hf", "rung4_header",
    "published_gguf_header", "chat_template_claims", "CONF_CHAT_TEMPLATE",
    "read_header", "safetensors_fingerprint", "safetensors_is_adapter",
    "CardReadPolicy", "CardReader", "classify",
]
