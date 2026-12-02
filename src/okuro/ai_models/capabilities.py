# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The discovery page's read model, capability first (discovery
#          redesign P1, plan ba0b1151). Level 1: what okuro COULD do — one
#          capability per mode with interesting candidates, in plain words,
#          and what this machine already has for it. Level 2: EVERY option
#          (no top-3 cut — 21 of 24 picture-edit options were unreachable),
#          each with its licence (licence_evidence.view, unchanged), ONE
#          variant's download, whether it needs a base model that is not here,
#          its format and whether this is its main job; one option SUGGESTED by
#          a rule that judges fit for the owner (licence → base → main job →
#          format → size), separate from the news rank the notices keep.
# index:
#   PLAIN / KIND_OF / kind_of / plain        (plain capability words)
#   source_words                             (the source's own words, shown as such)
#   LIC_RANK | adapter_base | needs_base | file_format | main_job
#   suggest_key | why_suggested              (THE suggestion rule)
#   facts_of                                 (strong at, sound, uncensored, stated numbers, speed here)
#   capabilities                             (API: GET .../discoveries/capabilities)
# AGENT_HEADER_END -->
"""Capability-first discovery read model.

The judgement (:mod:`judgement`) decides WHICH discovered models are
interesting and why (triggers). This module only regroups the same shaped
items by what the owner could do with them and adds the facts the page needs
to choose: nothing here re-judges a row, and every Try still goes through
:func:`judgement.decide` (licence confirm on every Try, owner decision
776c7b47).

``capabilities()`` returns ``{capabilities: [...], models: {catalog_id:
item}, total, set_aside}``. A model shown under several capabilities is sent
once (``models``); a capability lists its options as ``{catalog_id,
main_job, target}`` in suggestion order, the first being ``suggested``.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Iterable, Optional

from okuro.units import gb_of

from . import judgement as J

log = logging.getLogger(__name__)

#: What a mode lets the owner DO, in plain words: (name, one line). Product
#: words for the discovery page — the registry's ``label`` stays the compact
#: arrow form used everywhere else.
PLAIN: dict[str, tuple[str, str]] = {
    "t2i": ("Make a picture from a description", "Describe it, get a picture."),
    "i2i": ("Turn a picture into a new picture",
            "Keep the pose, edges or depth of one picture, change the rest."),
    "i2i-edit": ("Edit a picture by saying what to change",
                 "\"Make the sky orange\", \"remove the cup\" — in words."),
    "inpaint": ("Repaint one part of a picture", "Mark an area, describe what goes there."),
    "upscale": ("Make a picture sharper and larger", "Raise the resolution and detail of a still."),
    "cutout": ("Cut the subject out of a picture",
               "Remove the background, keep the person or product."),
    "segment": ("Mark the regions of a picture",
                "A mask for each region it finds, or for the one you point at."),
    "depth": ("Measure depth in a picture", "A map of near and far, for 3D and effects."),
    "t2v": ("Make a video from a description", "Describe a scene, get a short clip."),
    "i2v": ("Turn a picture into a video", "Animate a still picture into a short clip."),
    "flf2v": ("Make a video between a first and a last picture",
              "Two stills, and the motion in between."),
    "r2v": ("Make a video that keeps people and places from pictures",
            "Pictures of a person, an outfit or a place stay the same in the clip."),
    "v2v": ("Change an existing video", "Restyle or rework a clip you already have."),
    "video-upscale": ("Make a video sharper and larger", "Raise the resolution and detail of a clip."),
    "a2v": ("Make a video from sound", "The audio drives the picture."),
    "s2v-avatar": ("Make a portrait talk",
                   "A portrait and a voice recording become a talking video."),
    "lipsync": ("Sync the lips in a video to new speech",
                "Dub a clip so the mouth matches the new audio."),
    "t2a-video": ("Make a video with sound from a description",
                  "Describe a scene, get the clip with its own soundtrack."),
    "i2a-video": ("Turn a picture into a video with sound", "A still becomes a clip with matching audio."),
    "v2a": ("Add matching sound to a silent video",
            "Footsteps, wind, ambience — made from the picture."),
    "t2a": ("Make sound from a description", "Describe a sound, get the audio."),
    "t2m-music": ("Make music from a description", "Describe a style, get a track."),
    "song": ("Turn lyrics into a sung song", "Words and a style in, a sung track out."),
    "sfx": ("Make a sound effect from a description", "\"Door creak, wooden, slow\" — as audio."),
    "tts": ("Read text aloud", "Any text, spoken."),
    "voice-clone": ("Speak any text in a voice from a short sample",
                    "A few seconds of a voice, then any text in that voice."),
    "a2a": ("Clean up or transform sound",
            "Remove noise or echo, or change the character of a recording."),
    "s2s": ("Change the voice in a recording", "The same words, spoken in another voice."),
    "stt": ("Write down what is said", "Speech in, text out."),
    "i23d": ("Turn a picture into a 3D object", "A photo or drawing becomes a 3D model."),
    "t23d": ("Make a 3D object from a description", "Describe it, get a 3D model."),
    "vlm": ("Describe and answer questions about pictures",
            "Show it a picture or a screen, ask about it."),
    "text": ("Write and answer in text", "Chat, drafting, reasoning."),
    "code": ("Write and fix code", "Programming help: write, explain and repair code."),
    "embed": ("Search text by meaning",
              "Turns text into numbers so search finds meaning, not just words."),
}

#: The job a mode names, as the subject of a sentence ("Picture editing is
#: what it was made for.") — the suggestion's reasons say WHICH job.
JOB: dict[str, str] = {
    "t2i": "Making pictures from text", "i2i": "Turning pictures into new pictures",
    "i2i-edit": "Picture editing", "inpaint": "Repainting parts of pictures",
    "upscale": "Making pictures sharper", "cutout": "Cutting subjects out of pictures",
    "segment": "Marking regions in pictures",
    "depth": "Measuring depth in pictures", "t2v": "Making video from text",
    "i2v": "Turning pictures into video", "flf2v": "Making video between two pictures",
    "r2v": "Keeping people and places from pictures in video",
    "v2v": "Changing videos", "video-upscale": "Making videos sharper",
    "a2v": "Making video from sound", "s2v-avatar": "Making portraits talk",
    "lipsync": "Syncing lips to speech", "t2a-video": "Making video with sound from text",
    "i2a-video": "Turning pictures into video with sound", "v2a": "Adding sound to video",
    "t2a": "Making sound from text", "t2m-music": "Making music", "song": "Singing lyrics",
    "sfx": "Making sound effects", "tts": "Reading text aloud",
    "voice-clone": "Speaking in a voice from a sample", "a2a": "Cleaning up and changing sound",
    "s2s": "Changing voices", "stt": "Writing down speech",
    "i23d": "Turning pictures into 3D objects", "t23d": "Making 3D objects from text",
    "vlm": "Describing pictures", "text": "Writing text", "embed": "Searching text by meaning",
    "code": "Writing code",
}

#: What a mode makes, for the page's "what it makes" filter.
KIND_OF: dict[str, str] = {
    "video": "video", "audio+video": "video", "image": "picture", "mask": "picture",
    "depth": "picture", "normal": "picture", "audio": "sound", "text": "text",
    "embedding": "text", "3d": "3d",
}


def kind_of(mode: str) -> str:
    from . import modes as M

    m = M.MODES.get(mode)
    return KIND_OF.get(m.output, "other") if m else "other"


def plain(mode: str) -> tuple[str, str]:
    return PLAIN.get(mode) or (J._mode_label(mode), "")


#: The page's categories, in the order the category bar shows them (owner,
#: 2026-10-15: "no simple category selection … there is no text nor code
#: section"). One per capability; "code" is the text capability's code models.
CATEGORIES: tuple[str, ...] = ("text", "code", "vision", "picture", "video", "voice",
                               "sound", "3d")

#: mode → category. Every mode in :data:`modes.MODES` has one (a test holds it);
#: an unknown mode falls back to what it makes (:func:`kind_of`).
CATEGORY_OF: dict[str, str] = {
    "text": "text", "embed": "text",
    "vlm": "vision",
    "t2i": "picture", "i2i": "picture", "i2i-edit": "picture", "inpaint": "picture",
    "upscale": "picture", "cutout": "picture", "segment": "picture", "depth": "picture",
    "t2v": "video", "i2v": "video", "flf2v": "video", "r2v": "video", "v2v": "video",
    "video-upscale": "video", "a2v": "video", "s2v-avatar": "video", "lipsync": "video",
    "t2a-video": "video", "i2a-video": "video",
    "tts": "voice", "voice-clone": "voice", "s2s": "voice", "stt": "voice",
    "t2m-music": "sound", "song": "sound", "t2a": "sound", "sfx": "sound", "a2a": "sound",
    "v2a": "sound",
    "i23d": "3d", "t23d": "3d",
}

_KIND_CATEGORY = {"video": "video", "picture": "picture", "sound": "sound", "text": "text",
                  "3d": "3d"}


def category_of(key: str) -> str:
    """The category of a capability key (a mode, or :data:`CODE`)."""
    if key == CODE:
        return "code"
    return CATEGORY_OF.get(key) or _KIND_CATEGORY.get(kind_of(key), "text")


#: The capability key of the text models made for programming. Not a mode:
#: a code model is served and tried exactly like any text model (its options
#: keep ``mode`` "text"); only the page lists it on its own.
CODE = "code"

#: Names of models made for programming. ``coder`` anywhere except in
#: ``decoder`` and ``encoder``; ``code`` as its own word; the code lines whose names say it
#: once (Codestral, Devstral, StarCoder, CodeLlama, CodeGemma, CodeQwen,
#: JetBrains Mellum).
_CODE_NAME = re.compile(
    r"(?<!de)(?<!en)coder|(?<![a-z])code(?![a-z])|codestral|devstral|starcoder|codellama|"
    r"codegemma|codeqwen|codegen|(?<![a-z])mellum")
_CODE_TAGS = frozenset({"code", "coding", "code-generation"})


def is_code_model(row: dict) -> bool:
    """A text model made for programming, by its name or its source's tags."""
    names = " ".join(str(row.get(k) or "") for k in ("catalog_id", "display_name")).lower()
    if _CODE_NAME.search(names):
        return True
    tags = {str(t).lower() for t in J._loads(row.get("source_tags"), []) or []}
    return bool(tags & _CODE_TAGS)


#: Names of picture readers: they answer about a document or locate things,
#: they do not chat.
_READER_NAME = re.compile(r"ocr|(?<!s)pars(e|ing)|locate|caption|chart|layout|grounding|detect")


def writes_text(row: dict) -> bool:
    """A vision-language model that CHATS also writes text: the lab chat models
    are published as picture + text → text (Qwen3.8-27B, Gemma 4, GLM-5.3 —
    MEASURED 2026-10-15, all pipeline image-text-to-text), so without this
    the Text category would miss the models people write with. "Chats" = the
    source's ``conversational`` tag; an OCR / document / grounding reader
    (tag ``ocr`` or its name) does not count."""
    modes = set(J._loads(row.get("modes"), []) or [])
    if "vlm" not in modes or "text" in modes:
        return False
    tags = {str(t).lower() for t in J._loads(row.get("source_tags"), []) or []}
    if "conversational" not in tags or "ocr" in tags:
        return False
    names = " ".join(str(row.get(k) or "") for k in ("catalog_id", "display_name")).lower()
    return not _READER_NAME.search(names)


#: Source tags that are housekeeping, not a word about the model: the licence
#: and region, papers, the base-model links (the page shows the base), the
#: hosting / serving compatibility and the pipeline class.
_HOUSEKEEPING = ("license:", "region:", "arxiv:", "doi:", "base_model:", "deploy:", "type:",
                 "diffusers:", "endpoints_compatible", "autotrain_compatible",
                 "eval-results", "model-index", "text-generation-inference",
                 "text-embeddings-inference")
#: The words shown (the languages always, after them), and the point where a
#: list of language codes becomes a count.
SOURCE_WORDS_MAX, LANGUAGES_LISTED_MAX = 20, 8
_LANGUAGE_CODE = re.compile(r"^[a-z]{2}$")


def source_words(row: dict) -> list[str]:
    """The source's OWN words about a model — its tags (HF) or user tags
    (Civitai), housekeeping left out, in the source's order. Shown as the
    source's words, never as okuro's reading: what a model is limited to
    ("portrait-matting", "human-centric", "dataset:cityscapes", its languages)
    is often said only there (discovery precision 2026-10-25: 199 of 1,419
    rows named a scope or languages no word on the page showed). The language
    codes come last and are always kept; more than :data:`LANGUAGES_LISTED_MAX`
    become a count."""
    words: list[str] = []
    for t in J._loads(row.get("source_tags"), []) or []:
        t = str(t).strip()
        if t and not t.lower().startswith(_HOUSEKEEPING) and t not in words:
            words.append(t)
    langs = [w for w in words if _LANGUAGE_CODE.match(w)]
    rest = [w for w in words if w not in langs][:SOURCE_WORDS_MAX]
    if len(langs) > LANGUAGES_LISTED_MAX:
        return rest + [f"{len(langs)} languages"]
    return rest + langs


def variants_of(row: dict) -> list[str]:
    """The identity-variant tags of a model (lineage.IDENTITY_VARIANT_TAGS ·
    roleplay): the stored scan tags plus what the name says now, so a word the
    tagger learned after the scan counts without a rescan."""
    from .lineage import IDENTITY_VARIANT_TAGS, parse

    tags = {str(t) for t in J._loads(row.get("variant_tags"), []) or []}
    for name in (str(row.get("catalog_id") or "").split(":", 1)[-1],
                 str(row.get("display_name") or "")):
        if name:
            tags |= set(parse(name).variant_tags)
    return sorted(t for t in tags if t in IDENTITY_VARIANT_TAGS)


# --- the facts a choice needs -----------------------------------------------------

#: Licence readings, most permissive first (the chips' order).
LIC_RANK = {"commercial": 0, "conditional": 1, "unknown": 2, "non_commercial": 3,
            "not_here": 4}
_ADAPTER_TAG = "base_model:adapter:"
#: "not given" for the per-row values a caller that already read them passes on
#: (None is a real answer for both).
_UNSET: Any = object()


def adapter_base(row: dict, kind: Any = _UNSET) -> Optional[str]:
    """The base model an ADAPTER (LoRA) needs, or None when the row is not an
    adapter. Evidence: the source's ``base_model:adapter:<repo>`` tag, else a
    ``lora`` tag, or a Civitai upload of an adapter type
    (:func:`artifact_kind`), with the row's ``base_model``. An adapter whose
    base is not named returns ``""`` (it needs one; nobody said which).

    ``kind`` = ``artifact_kind(row)`` when the caller has it already."""
    tags = [str(t) for t in J._loads(row.get("source_tags"), []) or []]
    for t in tags:
        if t.lower().startswith(_ADAPTER_TAG):
            return t[len(_ADAPTER_TAG):].strip()
    variants = {str(t).lower() for t in J._loads(row.get("variant_tags"), []) or []}
    if ("lora" in variants or "lora" in {t.lower() for t in tags}
            or ((artifact_kind(row) if kind is _UNSET else kind) or {}).get("kind") == "lora"):
        return str(row.get("base_model") or "").strip()
    return None


#: Plain words per kind; ``{of}`` = the base model's name.
_KIND_WORDS = {
    "lora": ("LoRA", "an add-on for {of} — needs that base model",
             "an add-on — needs a base model the source does not name"),
    "quant": ("Quantized", "a smaller copy of {of}, same model", "a smaller copy of a model"),
    "finetune": ("Fine-tune", "{of}, trained further", "a model trained further"),
    "merge": ("Merge", "a blend of {of}", "a blend of several models"),
    "checkpoint": ("Checkpoint", "a full model on {of}", "a full model"),
    "derived": ("Derived", "built on {of}", "built on another model"),
    "original": ("Original", "the original release", "the original release"),
}


def _short(name: str) -> str:
    return str(name).rstrip("/").split("/")[-1]


def artifact_kind(row: dict) -> Optional[dict]:
    """WHAT a release is — ``{kind, label, text, of, others}``: a LoRA (an
    add-on that needs its base), a quantized copy, a fine-tune, a merge, a
    full checkpoint, or an original release — read by its source's adapter
    from the source's own words (``Source.release_kind``) and put in plain
    words here. None when the source said nothing okuro kept."""
    from .sources import source_of

    src = source_of(str(row.get("catalog_id") or ""))
    k = src.release_kind(row) if src is not None else None
    if not k:
        return None
    of, others = k.get("of"), int(k.get("others") or 0)
    if k["kind"] not in _KIND_WORDS:
        label = k.get("label") or k["kind"]
        return {"kind": k["kind"], "label": label, "text": label, "of": of, "others": 0}
    label, with_of, without = _KIND_WORDS[k["kind"]]
    text = with_of.format(of=_short(of)) if of else without
    if others:
        text += f" and {others} more"
    return {"kind": k["kind"], "label": label, "text": text, "of": of, "others": others}


def _base_rows(db, names: Iterable[str]) -> dict[str, dict]:
    ids = sorted({f"huggingface:{n}" for n in names if n and "/" in n})
    if not ids:
        return {}
    rows = db.fetchall(
        "SELECT catalog_id, display_name, install_state, install_unit, min_vram_gb "
        f"FROM model_discoveries WHERE catalog_id IN ({', '.join('?' for _ in ids)})",
        tuple(ids))
    return {dict(r)["catalog_id"].split(":", 1)[1]: dict(r) for r in rows}


def _unit_layouts(db, units: Iterable[str]) -> dict[str, str]:
    """unit_id → 'diffusers folder' when its weights sit in a diffusers
    pipeline layout (``transformer/…-0000x-of-0000y``), else 'single file'."""
    units = sorted({u for u in units if u})
    if not units:
        return {}
    try:
        rows = db.fetchall(
            "SELECT unit_id, rel_file FROM model_unit_files WHERE unit_id IN "
            f"({', '.join('?' for _ in units)})", tuple(units))
    except Exception:  # noqa: BLE001 — table predates 173
        return {}
    out: dict[str, str] = {}
    for r in rows:
        name = str(r["rel_file"]).rsplit("/", 1)[-1].lower()
        if name.startswith("diffusion_pytorch_model"):
            out[r["unit_id"]] = "diffusers folder"
        else:
            out.setdefault(r["unit_id"], "single file")
    return out


def needs_base(row: dict, bases: dict[str, dict], layouts: dict[str, str],
               base_files: dict[str, list], comfy: Optional[dict] = None,
               base: Any = _UNSET) -> Optional[dict]:
    """``{name, catalog_id, present, on_disk, download_gb, basis}`` for an
    adapter, else None.

    ``present``: the base is on this machine in a form okuro's Recipes load —
    True / False, None when okuro has no row for it. okuro's Recipes run in
    ComfyUI, whose model loaders read single-file weights; a base that sits
    here only as a diffusers pipeline folder (``transformer/…-0000x-of-
    0000y``) is therefore NOT present (okuro's reading). ``on_disk`` still
    names that copy and its layout, so the page can say what is there.
    ``download_gb`` is ONE variant of the base: a ComfyUI single-file
    variant when the catalog knows one (:func:`_comfy_single_files` — what a
    Recipe loads), else one variant of the base's own repository.

    ``base`` = ``adapter_base(row)`` when the caller has it already."""
    if base is _UNSET:
        base = adapter_base(row)
    if base is None:
        return None
    if not base:
        return {"name": None, "catalog_id": None, "present": None, "on_disk": None,
                "download_gb": None, "basis": "the source names no base model"}
    b = bases.get(base)
    if "/" not in base:                   # a family name (Civitai's baseModel), no repo
        return {"name": base, "catalog_id": None, "present": None, "on_disk": None,
                "download_gb": None,
                "basis": "the source names a model family, not a download — okuro cannot "
                         "tell yet whether it is on this machine"}
    cid = f"huggingface:{base}"
    if b is None:
        return {"name": base.split("/")[-1], "catalog_id": cid, "present": None,
                "on_disk": None, "download_gb": None,
                "basis": "okuro has not catalogued this base model"}
    state = b.get("install_state")
    present = True if state == "present" else False if state in ("absent", "gone") else None
    on_disk = None
    if present and b.get("install_unit"):
        on_disk = {"unit": b["install_unit"],
                   "layout": layouts.get(b["install_unit"], "unknown")}
        if on_disk["layout"] == "diffusers folder":
            present = False
    single = (comfy or {}).get(base) if not present else None
    ov = single or (J.one_variant(base_files.get(cid) or []) if not present else None)
    if present:
        basis = "already on this machine"
    else:
        basis = ((f"the ComfyUI single file {single['file']} from {single['repo']}" if single
                  else (ov or {}).get("basis") or "no manifest for the base model")
                 + ("; the copy on this machine is a diffusers folder, which okuro's Recipes "
                    "(ComfyUI) do not load" if on_disk else ""))
    return {"name": (b.get("display_name") or base).split("/")[-1], "catalog_id": cid,
            "present": present, "on_disk": on_disk,
            "download_gb": (ov or {}).get("gb"), "basis": basis}


def _key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


def _comfy_single_files(db, bases: Iterable[str]) -> dict[str, dict]:
    """base repo → ``{gb, repo, file}``: the smallest ComfyUI single-file
    variant of that base the catalog knows — a main-weights file in a
    ComfyUI repackage (Comfy-Org, or any repo laid out in ComfyUI folders)
    whose name, without its precision words, IS the base's name
    (``qwen_image_edit_2511_fp8mixed`` for Qwen/Qwen-Image-Edit-2511). The
    text encoder / VAE are not added: they are often shared and already here."""
    keys = {_key(b.split("/")[-1]): b for b in bases if b}
    if not keys:
        return {}
    try:
        rows = db.fetchall(
            "SELECT catalog_id, path, size_bytes FROM model_release_files "
            "WHERE role = 'primary' AND (path LIKE '%diffusion_models/%' "
            "OR path LIKE '%checkpoints/%' OR path LIKE '%unet/%')")
    except Exception:  # noqa: BLE001 — table predates 173
        return {}
    out: dict[str, dict] = {}
    for r in rows:
        name = str(r["path"]).rsplit("/", 1)[-1]
        if not name.lower().endswith(J._WEIGHT_EXT):
            continue
        stem = _key(J._stem(J._SHARD_RE.sub("", name.rsplit(".", 1)[0])))
        base = keys.get(stem)
        if base is None:
            continue
        gb = round(gb_of(int(r["size_bytes"] or 0)), 2)      # a download: decimal GB
        if base not in out or gb < out[base]["gb"]:
            out[base] = {"gb": gb, "repo": str(r["catalog_id"]).split(":", 1)[-1], "file": name,
                         "basis": "smallest ComfyUI single-file variant"}
    return out


def file_format(row: dict) -> Optional[str]:
    """``mlx`` (Apple-only), ``gguf`` or None, from the publisher and tags."""
    cid = str(row.get("catalog_id") or "")
    tags = {str(t).lower() for t in J._loads(row.get("source_tags"), []) or []}
    if J.apple_only(row):
        return "mlx"
    if "gguf" in tags or cid.lower().endswith("-gguf"):
        return "gguf"
    return None


def main_job(mode: str, pipeline_tag: Optional[str]) -> Optional[bool]:
    """Is ``mode`` this model's own task (its HF ``pipeline_tag``, or a mode
    that refines it)? None when the source states no task."""
    from . import modes as M

    if not pipeline_tag:
        return None
    task = set(M.HF_TASK_TAGS.get(str(pipeline_tag), ()))
    if not task:
        return None
    m = M.MODES.get(mode)
    return mode in task or bool(m and set(m.refines) & task)


# --- THE suggestion rule -------------------------------------------------------------


def _worst_licence(item: dict, card_licence: Optional[str] = None) -> str:
    lic = item.get("licence") or {}
    states = [x.get("state") for x in lic.get("licences") or []] or [lic.get("state")]
    if card_licence:
        states.append(card_licence)
    states = [s for s in states if s in LIC_RANK] or ["unknown"]
    return max(states, key=lambda s: LIC_RANK[s])


def suggest_key(item: dict, opt: dict, card_licence: Optional[str] = None) -> tuple:
    """Order of options inside a capability, best for the owner first. In
    this order: Apple-only format (out) · licence reading, the strictest of
    the model's and its base's (and the model card's, when its digest says
    so) · needs a base model that is not here · not this model's main job ·
    a download okuro cannot size (a collection, no manifest, under
    :data:`MIN_TRUSTED_GB` — a code repo, not weights) · popularity
    (downloads, likes, trending; 0.1 steps) · one variant's download ·
    catalog id. A fit-for-the-owner rule, NOT a quality verdict;
    the notices keep :func:`judgement.rank_key` (news)."""
    nb = item.get("needs_base") or {}
    b = item.get("budget") or {}
    gb = b.get("one_variant_gb")
    return (item.get("format") == "mlx",
            LIC_RANK[_worst_licence(item, card_licence)],
            bool(nb) and nb.get("present") is not True,
            opt.get("main_job") is False,
            gb is None or gb < MIN_TRUSTED_GB or bool(b.get("collection")),
            -round(float(item.get("popularity") or 0), 1),
            gb if gb is not None else float("inf"),
            item["catalog_id"])


#: A manifest smaller than this holds no real weights (code, configs).
MIN_TRUSTED_GB = 0.01

_LIC_WHY = {
    "commercial": "Its licence likely allows commercial use (okuro's reading).",
    "conditional": "Its licence likely has conditions — read them (okuro's reading).",
    "unknown": "okuro could not read its licence — read it before you use it.",
    "non_commercial": "Its licence is likely not for commercial use (okuro's reading).",
    "not_here": "Its licence likely does not cover your country (okuro's reading).",
}


def why_suggested(item: dict, opt: dict, others: list[dict],
                  card_licence: Optional[str] = None, mode: Optional[str] = None) -> list[str]:
    """The suggestion's reasons, in plain words — the same facts the rule
    used, nothing else. The licence reading is NOT repeated (it is on the
    option's face); what the MODEL CARD says about use is, when it joined
    the rule."""
    job = JOB.get(mode or "", "")
    out = []
    if opt.get("main_job"):
        out.append(f"{job} is what it was made for." if job else "This is what it was made for.")
    elif opt.get("main_job") is False:
        out.append("It can do this, but it was made for something else.")
    if card_licence in _CARD_WHY:
        out.append(_CARD_WHY[card_licence])
    nb = item.get("needs_base")
    if nb and nb.get("present") is True:
        out.append("The base model it needs is already on this machine.")
    elif nb:
        out.append("It needs a base model that is not on this machine yet.")
    pop = float(item.get("popularity") or 0)
    if others and pop > 0 and all(float(o.get("popularity") or 0) <= pop for o in others):
        out.append("The most downloaded and liked of these options.")
    gb = (item.get("budget") or {}).get("one_variant_gb")
    if gb is not None and all(
            ((o.get("budget") or {}).get("one_variant_gb") or float("inf")) >= gb
            for o in others):
        out.append("The smallest download of these options.")
    if item.get("format") == "mlx":
        out.append("Only for Apple computers.")
    return out


_CARD_WHY = {
    "commercial": "Its model card says commercial use is allowed.",
    "conditional": "Its model card says it may be used under conditions.",
    "non_commercial": "Its model card says it is not for commercial use.",
}


# --- the read model -------------------------------------------------------------------


def module_engines() -> dict[str, list[dict]]:
    """mode → the engines okuro's Modules HAVE for it, live or not:
    ``[{ability, engine, state}]`` with state ready (tested and kept) ·
    trial (tested, on trial, not kept yet) · not tested. covered_modes()
    counts only ready engines; this is what the page says about the rest."""
    from .abilities import bundle_family
    from .better import is_trial
    from .bundle import activation_state_of, scan_bundles
    from .installed_modes import _SEED_BY_CAP, seed_claims

    out: dict[str, list[dict]] = {}
    for b in scan_bundles():
        row = _SEED_BY_CAP.get(b.capability)
        if row is None:
            continue
        act = activation_state_of(b.qualification)
        state = ("trial" if is_trial(b) else "ready" if act == "activated"
                 else "failed" if act == "failed" else "not tested")
        for c in seed_claims(b.capability, bundle_family(b), engine=b.id):
            out.setdefault(c.mode, []).append(
                {"ability": row["ability"], "engine": getattr(b, "display_name", None) or b.id,
                 "state": state})
    return out


def _ability_names(abilities: Iterable[str]) -> str:
    return ", ".join(J._ABILITY_NAME.get(a) or str(a).title() for a in abilities)


def _on_machine(mode: str, covered: dict, installed: dict,
                engines: Optional[dict] = None) -> dict:
    """What this machine already has for a mode, checked against the live
    Module list: ``state`` module (a ready engine serves it) · trial (only an
    engine on trial does) · not tested (an engine is there, untested) ·
    weights (models on disk, no Module) · none."""
    cov = covered.get(mode) or {}
    abilities = [a for a in cov.get("abilities") or [] if a]
    weights = [{"name": e.get("name"), "kind": e.get("kind")}
               for e in (installed.get(mode) or [])][:5]
    eng = [e for e in (engines or {}).get(mode) or [] if e.get("state") != "failed"]
    trial = [e for e in eng if e["state"] == "trial"]
    untested = [e for e in eng if e["state"] == "not tested"]
    if abilities:
        state, text = "module", (f"okuro already does this with {_ability_names(abilities)} — "
                                 "these are newer options.")
    elif trial:
        names = _ability_names(dict.fromkeys(e["ability"] for e in trial))
        state, text = "trial", (f"okuro already does this on trial in {names} — not kept "
                                "yet. These are other options.")
    elif untested:
        names = _ability_names(dict.fromkeys(e["ability"] for e in untested))
        state, text = "not tested", (f"{names} has an engine for this that is not tested yet. "
                                     "These are other options.")
    elif weights:
        state, text = "weights", ("No okuro Module does this yet. Models that can do it are "
                                  "already on this machine.")
    else:
        state, text = "none", "Nothing on this machine does this yet."
    return {"state": state, "modules": abilities, "weights": weights,
            "weights_count": len(installed.get(mode) or []),
            "engines": eng, "text": text}


def _item(r: dict, shaped: dict, bases, layouts, files, comfy=None,
          kind: Any = _UNSET, base: Any = _UNSET) -> dict:
    org = J.publisher_of(r["catalog_id"])
    return {**shaped,
            "publisher": org, "pipeline_tag": r.get("pipeline_tag"),
            "first_seen_at": r.get("first_seen_at"), "popularity": r.get("score"),
            "format": file_format(r), "variants": variants_of(r),
            # what the release IS (a LoRA, a quantized copy, a fine-tune …)
            "artifact": artifact_kind(r) if kind is _UNSET else kind,
            # the source's own words: the scope and languages it states
            "source_words": source_words(r),
            # a row okuro hides from every view — it reaches this item only
            # where hidden rows are listed (okuro.ai_models.hidden)
            "hidden": _hidden(r),
            # the judge's verdict: worth a look (news), else it runs here and
            # adds nothing new — a label and a filter, never a gate
            "interesting": bool(r.get("interesting")),
            "needs_base": needs_base(r, bases, layouts, files, comfy, base=base)}


#: Variant tags that say a model makes what others refuse.
_UNCENSORED_TAGS = {"uncensored", "abliterated", "nsfw", "unrestricted"}


def facts_of(r: dict, s: dict, runs: list[dict],
             base: Any = _UNSET) -> tuple[dict, Optional[dict]]:
    """What the card shows at a glance (owner 2026-10-31): where the model is
    strong (the digest's quote-checked lines), whether it makes sound, whether
    it is uncensored, its steps / output / size as its card states them, the
    times its card states — and ``speed_here`` (speed_here.estimate: from a
    run measured here, else the card's own time scaled to this card)."""
    from . import modes as M
    from . import speed_here as SH

    dg = s.get("digest") or {}
    f = dg.get("facts") or {}
    ids = [m if isinstance(m, str) else (m or {}).get("id")
           for m in J._loads(r.get("modes"), []) or []]
    ids = [m for m in ids if m]
    main = (s.get("target") or {}).get("mode") or (ids[0] if ids else None)
    media: set = set()
    for m in ids or ([main] if main else []):
        media |= M.output_media(m)
    medium = ("video" if "video" in media else next(iter(sorted(media)), None))
    # a mode with sound says so; a video mode without it says nothing either
    # way — only the card can say "silent"
    sound = True if (medium == "video" and "audio" in media) else None
    if sound is not True and isinstance(f.get("sound"), dict):
        sound = f["sound"]["value"]
    tags = {str(t).lower() for t in J._loads(r.get("variant_tags"), []) or []}
    uncensored = (True if tags & _UNCENSORED_TAGS
                  or str(r.get("category") or "").endswith("-nsfw") else None)
    if uncensored is None and isinstance(f.get("uncensored"), dict):
        uncensored = f["uncensored"]["value"]
    steps = (f.get("steps") or {}).get("value")
    facts = {"strong": [g["text"] for g in dg.get("good") or []][:3],
             "weak": [g["text"] for g in dg.get("limits") or []][:3],
             "sound": sound, "uncensored": uncensored, "steps": steps,
             "output": (f.get("output") or {}).get("text"),
             "size_gb": (f.get("size_gb") or {}).get("value"),
             "card_speed": [{"gpu": c["gpu"], "seconds": c["seconds"], "quote": c["quote"]}
                            for c in f.get("speed") or []],
             "read_by": dg.get("model") if dg.get("kind") == "ai" else None}
    try:
        addon = adapter_base(r) if base is _UNSET else base
        speed = SH.estimate(name=str(r.get("display_name") or r["catalog_id"]),
                            base=addon or r.get("base_model"),
                            medium=medium, mode=main, steps=steps,
                            card_speed=facts["card_speed"], found=runs,
                            addon=addon is not None)
    except Exception as exc:  # noqa: BLE001 — an estimate never breaks the page
        log.debug("speed estimate of %s failed: %s", r.get("catalog_id"), exc)
        speed = None
    return facts, speed


def _covered_target(mode: str, covered: dict) -> dict:
    """The existing Module a model joins for a mode okuro already covers
    (the same shape :func:`judgement._target` gives its own mode)."""
    ab = ((covered.get(mode) or {}).get("abilities") or [None])[0]
    return {"kind": "existing", "module": ab, "mode": mode,
            "label": f"add to {J._ABILITY_NAME.get(ab, ab)} ({J._mode_label(mode)})"}


def _hidden(row: dict) -> bool:
    from .hidden import row_is_hidden

    return row_is_hidden(row)


def capabilities(*, db=None, covered: Optional[dict] = None,
                 installed: Optional[dict] = None, include: Iterable[str] = (),
                 card_licences: Optional[dict[str, str]] = None,
                 engines: Optional[dict] = None) -> dict:
    """THE discovery page, capability first.

    Rows (owner go 2026-10-20, discovery report 0956b68f): EVERY judged row
    that runs here — the judge's interesting rows (:func:`judgement.for_you`)
    AND the ones it found "nothing new" but that fit this computer and are not
    excluded by their licence — not installed, not dismissed; "Not now" set
    aside and counted, listed in ``set_aside_ids`` with ``include=("later",)``.
    The judge's verdict is a label on each model (``interesting``) and a
    filter on the page, never a gate. Placement: a row goes to EVERY mode it
    does — each NEW mode it would add (its T2 modes, target a new Module) and
    each covered mode (target that mode's own Module); before, a model went
    under one mode only, so a picture model that could also edit was missing
    from "Make a picture". One model counts once per capability
    (:func:`judgement.model_identity`; the others are its ``same_model``);
    interesting options come first. Every capability carries ALL its options,
    ``count == len(options)``.

    ``card_licences``: catalog_id → a licence state the model card states;
    by default read from the model-card digests (:mod:`digest`, P2). It
    joins the suggestion rule, never the licence reading. ``engines``: the
    Modules' engines per mode (:func:`module_engines`) for ``on_machine``."""
    include = {str(i).strip() for i in include or () if str(i).strip()}
    if db is None:
        from okuro.db import get_db

        db = get_db()
    if covered is None:
        try:
            from .installed_modes import covered_modes

            covered = covered_modes()
        except Exception:  # noqa: BLE001
            covered = {}
    if installed is None:
        try:
            from .installed_modes import installed_modes

            installed = installed_modes(db=db, min_confidence=0.8)
        except Exception:  # noqa: BLE001
            installed = {}
    if engines is None:
        try:
            engines = module_engines()
        except Exception:  # noqa: BLE001
            engines = {}
    have = {r["name"] for r in db.fetchall("PRAGMA table_info(model_discoveries)")}
    if not set(J._JUDGE_COLS) <= have:
        return {"capabilities": [], "models": {}, "total": 0, "judged": False, "set_aside": 0}
    from okuro.ai_models.hidden import visible

    # hidden rows (okuro.ai_models.hidden) are on no view
    rows = visible(dict(r) for r in db.fetchall(
        "SELECT * FROM model_discoveries WHERE judged_at IS NOT NULL "
        "AND status NOT IN ('installed', 'dismissed') "
        "AND COALESCE(install_state, '') != 'present' "
        # the judge's "worth a look" is a label, not the gate: every row that
        # fits this computer and whose licence does not exclude it is listed
        "AND (interesting = 1 OR (fit_gpu IS NOT NULL "
        "     AND COALESCE(licence_state, '') != 'not_here')) "
        "ORDER BY interesting DESC, judge_score DESC, last_seen_at DESC"))
    dec = J._decisions(db)
    aside = [r for r in rows if (dec.get(r["catalog_id"]) or {}).get("decision") in J.SET_ASIDE]
    shown = [r for r in rows if (dec.get(r["catalog_id"]) or {}).get("decision") not in J.SET_ASIDE]
    want = shown + (aside if "later" in include else [])
    try:
        from .fitting import best_fits

        fits = best_fits([r["catalog_id"] for r in want], subject_kind="release") if want else {}
    except Exception:  # noqa: BLE001
        fits = {}
    from .licence_evidence import base_licence_ids

    lic_bases = base_licence_ids(db, (r.get("base_model") for r in want))
    # what each row IS and the base it needs, read once per row: five readers
    # below used to decode the same tags again (6,424 adapter reads for 1,606 rows)
    kinds = {r["catalog_id"]: artifact_kind(r) for r in want}
    adapters = {r["catalog_id"]: adapter_base(r, kinds[r["catalog_id"]]) for r in want}
    base_names = {b for b in adapters.values() if b}
    bases = _base_rows(db, base_names)
    files = J._manifest_files(db, [r["catalog_id"] for r in want]
                              + [f"huggingface:{b}" for b in base_names])
    man = J._manifest_sizes(db, [r["catalog_id"] for r in want])
    layouts = _unit_layouts(db, (b.get("install_unit") for b in bases.values()))
    comfy = _comfy_single_files(db, base_names)
    from .describe import descriptions_for
    from .digest import digests_for

    digs = digests_for(db, [r["catalog_id"] for r in want])
    descs = descriptions_for(db, [r["catalog_id"] for r in want])
    # what was measured here, once for the page (speed_here.estimate)
    try:
        from .speed_here import anchors

        runs = anchors(db=db)
    except Exception as exc:  # noqa: BLE001 — no run records: no estimates
        log.debug("no measured runs: %s", exc)
        runs = []
    # Only a card that says "not for commercial use" changes the rule: the
    # reading of the uploader's tag already covers the permissive cases, and
    # an LLM's "commercial" / "conditional" is not checked beyond its quote.
    # It reads the UNGATED card read (licence_rank): the page's licence line
    # is filtered, the rule never gets less strict for it (2026-11-01).
    cl = {cid: "non_commercial" for cid, d in digs.items()
          if d.get("licence_rank") == "non_commercial"}
    cl.update(card_licences or {})

    def shape(r: dict) -> dict:
        kind, addon = kinds[r["catalog_id"]], adapters[r["catalog_id"]]
        s = J._shape(r, covered, fits, dec, man, lic_bases)
        quant = s["fit"].get("quant")
        s["budget"] = J.budget(r, manifest=man.get(r["catalog_id"]),
                               best=fits.get(r["catalog_id"]), quant=quant,
                               files=files.get(r["catalog_id"], []),
                               adapter=addon is not None)
        s["digest"] = digs.get(r["catalog_id"])
        # what the model is, in its source's own words (describe.py); None =
        # not read yet, {"text": None} = the source gives none okuro can use
        s["description"] = descs.get(r["catalog_id"])
        # where it is strong, sound, uncensored, its own stated numbers, and
        # how fast it is HERE (owner 2026-10-31)
        s["facts"], s["speed_here"] = facts_of(r, s, runs, base=addon)
        return _item(r, s, bases, layouts, files, comfy, kind=kind, base=addon)

    models = {r["catalog_id"]: shape(r) for r in shown}
    raw = {r["catalog_id"]: r for r in shown}
    placed: dict[str, list[str]] = {}
    own_modes: dict[str, set] = {}
    for cid, it in models.items():
        # every mode the model does: its new ones (T2) and the covered ones
        where = list(dict.fromkeys(
            [m for m in J._t2_modes(it["triggers"]) if m]
            + [m for m in [it["target"].get("mode")] if m]
            + [m["id"] for m in it.get("modes") or [] if m.get("id")]))
        own_modes[cid] = set(where)
        if "vlm" in where and writes_text(raw[cid]):
            where.append("text")                  # a chat model that also sees
        for m in where:
            ckey = CODE if m == "text" and is_code_model(raw[cid]) else m
            if cid not in placed.get(ckey, []):
                placed.setdefault(ckey, []).append(cid)
    caps = []
    for ckey, ids in placed.items():
        mode = "text" if ckey == CODE else ckey
        new = mode not in covered
        opts = []
        for cid in ids:
            own = models[cid]["target"]
            # a mode the model itself does joins that mode's Module; a listing
            # by the chat-model-that-sees rule keeps its own target (it is
            # tried like the vision model it is)
            target = (J._new_target(mode) if new
                      else own if own.get("mode") == mode or mode not in own_modes[cid]
                      else _covered_target(mode, covered))
            job = main_job(mode, raw[cid].get("pipeline_tag"))
            if mode == "text" and writes_text(raw[cid]):
                job = True                        # chatting IS its job
            opts.append({"catalog_id": cid, "target": target, "main_job": job})
        # the judge's "worth a look" first, then the owner's fit rule
        opts.sort(key=lambda o: (not models[o["catalog_id"]]["interesting"],)
                  + suggest_key(models[o["catalog_id"]], o, cl.get(o["catalog_id"])))
        kept, seen = [], {}
        for o in opts:                       # D2e: one model once per capability
            key = J.model_identity(o["catalog_id"])
            if key in seen:
                seen[key]["same_model"].append(o["catalog_id"])
                continue
            o["same_model"] = []
            seen[key] = o
            kept.append(o)
        best = kept[0]
        bi = models[best["catalog_id"]]
        lic: dict[str, int] = {}
        for o in kept:
            st = models[o["catalog_id"]]["licence"]["state"]
            lic[st] = lic.get(st, 0) + 1
        name, what = plain(ckey)
        ability = None if new else (covered[mode].get("abilities") or [None])[0]
        caps.append({
            "key": ckey, "category": category_of(ckey),
            "mode": mode, "label": J._mode_label(mode), "name": name, "what": what,
            "kind": kind_of(mode), "status": "new" if new else "covered",
            "via": ability,
            "via_name": (J._ABILITY_NAME.get(ability) or str(ability).title()) if ability else None,
            "on_machine": _on_machine(mode, covered, installed, engines),
            "count": len(kept), "licence": lic,
            "fit": {"full_speed": sum(1 for o in kept
                                      if models[o["catalog_id"]]["fit"].get("speed") == "fast")},
            "suggested": {"catalog_id": best["catalog_id"],
                          "why": why_suggested(bi, best, [models[o["catalog_id"]]
                                                          for o in kept[1:]],
                                               cl.get(best["catalog_id"]), ckey)},
            "options": kept,
        })
    caps.sort(key=lambda c: (c["status"] != "new",
                             suggest_key(models[c["suggested"]["catalog_id"]],
                                         c["options"][0])[:2],
                             -c["count"], c["key"]))
    out = {"schema": "okuro.discovery.capabilities/v1", "capabilities": caps,
           "models": models, "total": len(models), "judged": True, "set_aside": len(aside)}
    if "later" in include:
        out["set_aside_items"] = [shape(r) for r in aside]
    return out


__all__ = ["PLAIN", "JOB", "KIND_OF", "module_engines", "LIC_RANK", "kind_of", "plain", "adapter_base",
           "artifact_kind",
           "needs_base", "file_format", "main_job", "suggest_key", "why_suggested",
           "capabilities"]
