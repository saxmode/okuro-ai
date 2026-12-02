# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: MCP/CLI-facing thin layer over the generation stack. Constructs the
#          default GenerationService (Broker + ComfyAdapter + workflow registry),
#          runs a generation, and persists the result to the generations dir —
#          so sense/mcp_tools.py just delegates + formats (mirrors how the
#          resonance tools delegate to okuro.resonance). A model runs through
#          its REGISTERED workflow; okuro picks no model by family and ships no
#          family graph (Onboarding v2 P5).
# index:
#   def _default_service / _optimize_for / _output_dir
#   def run_generation      (prompt -> saved image paths + meta)
#   def workflow_status     (readiness check)
# AGENT_HEADER_END -->
"""Thin service layer the ComfyUI MCP tools delegate to.

Endpoint config: the adapter discovers a live ComfyUI from
``OKURO_COMFYUI_ENDPOINTS`` (comma-separated), else launches one. On the reference host
that is ``http://127.0.0.1:13003`` (the containerized ComfyUI). Output lands in
``OKURO_GENERATIONS_DIR`` (default ``~/.okuro/generations``) — a stand-in until
the media-library filestore exists.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Optional

logger = logging.getLogger("okuro.inference.gen_tools")

from okuro.inference.comfy import ComfyAdapter
from okuro.inference.comfy_registry import GenerativeWorkflowRegistry
from okuro.inference.generation import GenerationRequest, GenerationService
from okuro.db.engine import okuro_home


def _output_dir() -> Path:
    return Path(os.environ.get(
        "OKURO_GENERATIONS_DIR", str(okuro_home() / "generations")))


def _optimize_for(prompt: str, model_id: Optional[str]) -> dict:
    """Prompt plan from the model's OWN ingested prompting block (none: the
    words as given) — never a family dialect table (Onboarding v2 P5)."""
    from okuro.ai_models.optimize import optimize_prompt, resolve_prompting

    block = None
    if model_id:
        try:
            block = resolve_prompting(model_id)
        except Exception:
            block = None
    return optimize_prompt(prompt, block)


def _default_service() -> GenerationService:
    from okuro.inference.broker import Broker
    adapter = ComfyAdapter(Broker())
    registry = GenerativeWorkflowRegistry()
    return GenerationService(adapter, registry, optimize=_optimize_for)


# BundleFile.role → the component slot it fills for a diffusion model.
_VAE_ROLES = {"vae"}
_CLIP_ROLES = {"text_encoder", "text_encoders", "clip", "encoder"}
_UNET_ROLES = {"weights", "unet", "diffusion", "diffusion_model"}
# Conditioning components a plain text-to-video/-image graph does not load.
_AUX_ROLES = {"audio_encoder"}
_WEIGHT_EXTS = (".safetensors", ".sft")


def _classify_diffusion_files(bundle) -> tuple[list, list, list]:
    """Partition a bundle's weight files into (primary/unet, vae, text-encoders).

    Only real weight files (.safetensors/.sft) count — tokenizer/config/template
    files are ignored. Role wins; an unroled weight is treated as primary.
    """
    primary, vae, clips = [], [], []
    for f in bundle.files:
        if not f.name.lower().endswith(_WEIGHT_EXTS):
            continue
        role = (f.role or "").lower()
        if role in _AUX_ROLES or role.startswith("lora"):
            continue   # conditioning / adapters: never the primary weights
        if role in _VAE_ROLES:
            vae.append(f)
        elif role in _CLIP_ROLES:
            clips.append(f)
        else:
            primary.append(f)
    primary.sort(key=lambda f: (f.role != "weights", f.name))  # weights-role first
    clips.sort(key=lambda f: f.name)
    return primary, vae, clips


def resolve_model(model_id: str, *, home=None, bundles_root=None) -> Optional[dict]:
    """Resolve an installed okuro model to what ComfyUI needs.

    Loads the bundle and links its weight(s) into okuro's ComfyUI model dirs, so
    ComfyUI sees exactly okuro's managed models. Two shapes (V4 fix — previously
    only the first .safetensors was linked, silently breaking split-weight
    models):

    * **all-in-one checkpoint** (one weight, no separate CLIP/VAE) → linked into
      ``checkpoints/``; returns ``loader="checkpoint"`` + ``ckpt_name``.
    * **split weights** (Flux/SD3.5: UNET + text-encoders + VAE as separate
      files) → each linked into its dir (``diffusion_models``/``text_encoders``/
      ``vae``); returns ``loader="components"`` + ``components={unet, clip:[…],
      vae}``.

    Returns None when ``model_id`` is not an okuro bundle (caller then supplies
    an explicit ckpt_name + family).
    """
    from okuro.ai_models.bundle import bundles_root as _broot, load_bundle
    from okuro.inference import comfy_install

    base = Path(bundles_root) if bundles_root is not None else _broot()
    bundle = load_bundle(base / model_id)
    if bundle is None:
        return None
    primary, vae, clips = _classify_diffusion_files(bundle)
    if not primary:
        return None
    prompting = bundle.prompting or {}
    files_dir = bundle.path / "files"
    common = {
        "family": prompting.get("family"),
        "license": bundle.license,
        "capability": bundle.capability,
        "vram_gb": bundle.vram_gb,
        "base_model": prompting.get("base_model"),
    }
    # Split-weight model: separate text-encoders (Flux/SD3.5) → link every
    # component into its ComfyUI dir, not just the first file.
    if clips:
        unet_link = comfy_install.link_model(
            files_dir / primary[0].name, bundle.capability, home=home,
            kind="diffusion_models")
        clip_links = [comfy_install.link_model(
            files_dir / c.name, bundle.capability, home=home, kind="text_encoders")
            for c in clips]
        vae_link = comfy_install.link_model(
            files_dir / vae[0].name, bundle.capability, home=home, kind="vae"
        ) if vae else None
        return {
            **common,
            "loader": "components",
            "ckpt_name": unet_link.name,   # for meta/labelling only
            "components": {
                "unet": unet_link.name,
                "clip": [l.name for l in clip_links],
                "vae": vae_link.name if vae_link else "",
            },
        }
    # All-in-one checkpoint (SDXL/Pony/Illustrious/SD1.5 + all-in-one Flux).
    link = comfy_install.link_model(files_dir / primary[0].name, bundle.capability, home=home)
    return {**common, "loader": "checkpoint", "ckpt_name": link.name}


def _cloud_available() -> bool:
    """Is a bridge media provider installed AND authenticated right now."""
    try:
        from okuro.bridge import media

        return bool(media.availability(media.IMAGE)["available"])
    except Exception:  # noqa: BLE001 — availability must never break a picker
        return False


def _resolve_choices(preset, bundles, *, cloud_ok: bool) -> list[dict]:
    """Every curated choice for a preset, with runtime availability filled in.

    Local choices intersect with installed bundles; the cloud choice's
    "installed" is whether its CLI is usable. One list, one shape, so callers
    never branch on engine to read availability.
    """
    from okuro.inference import comfy_presets as cp

    out = []
    for ch in (preset.choices or []):
        cloud = ch.engine == cp.ENGINE_CLOUD
        # a local choice names no model of okuro's own (Onboarding v2 P5):
        # it is never resolved to an installed bundle by family
        out.append({
            "family": ch.family, "label": ch.label, "rationale": ch.rationale,
            "recommended": ch.recommended, "installed": cloud_ok if cloud else False,
            "model_id": _CLOUD_MODEL_ID if (cloud and cloud_ok) else None,
            "vram_gb": None, "source": "cloud" if cloud else "curated",
            "engine": ch.engine,
        })
    return out


# What a cloud choice reports as its "model". The provider owns the model and
# never names it, so the provider id is the honest answer.
_CLOUD_MODEL_ID = "antigravity"


def choice_for(preset_id: str, model_id: Optional[str] = None, *, bundles_root=None):
    """THE resolution SSOT: which curated choice will actually render this style.

    Order: an explicit ``model_id`` the user picked → the recommended choice if
    it is available → the first available choice → None. Local wins by curation
    order, not by rule: the recommended entry is a local checkpoint everywhere it
    exists, so a GPU box keeps its free local path and a GPU-less box falls
    through to the cloud entry automatically.

    Returns ``(choice, resolved_dict)`` or ``(None, None)``. Both
    ``candidates_for_preset`` (what the UI shows) and ``run_from_preset`` (what
    actually runs) go through here, so the panel can never disagree with reality.
    """
    from okuro.ai_models.bundle import scan_bundles
    from okuro.inference import comfy_presets as cp

    preset = cp.get_preset(preset_id)
    if preset is None:
        raise KeyError(f"unknown preset {preset_id!r}")
    bundles = list(scan_bundles(bundles_root))
    resolved = _resolve_choices(preset, bundles, cloud_ok=_cloud_available())

    picked = None
    if model_id:
        picked = next((r for r in resolved if r["model_id"] == model_id), None)
        if picked is None and model_id != _CLOUD_MODEL_ID:
            # An installed bundle the curation never listed — run it locally.
            return None, {"model_id": model_id, "label": model_id,
                          "family": preset.family, "installed": True,
                          "engine": cp.ENGINE_LOCAL}
    if picked is None:
        avail = [r for r in resolved if r["installed"]]
        picked = next((r for r in avail if r["recommended"]), None) or (
            avail[0] if avail else None)
    if picked is None:
        return None, None
    choice = next(c for c in preset.choices
                  if c.family == picked["family"] and c.engine == picked["engine"])
    return choice, {"model_id": picked["model_id"], "label": picked["label"],
                    "family": picked["family"], "installed": True,
                    "engine": picked["engine"]}


def candidates_for_preset(preset_id: str, *, bundles_root=None) -> dict:
    """Curated per-style model picker, with runtime availability resolved.

    Powers the Studio's "Model & prompt" disclosure (feature C): every curated
    choice (the cloud one — okuro curates no local model, Onboarding v2 P5)
    plus the default ``resolved`` pick. The pick comes from ``choice_for``,
    the same function ``run_from_preset`` dispatches on, so the panel cannot
    claim one model while another renders. Raises ``KeyError`` for an
    unknown preset.
    """
    from okuro.ai_models.bundle import scan_bundles
    from okuro.inference import comfy_presets as cp

    preset = cp.get_preset(preset_id)
    if preset is None:
        raise KeyError(f"unknown preset {preset_id!r}")
    out = _resolve_choices(preset, list(scan_bundles(bundles_root)),
                           cloud_ok=_cloud_available())
    _choice, resolved = choice_for(preset_id, bundles_root=bundles_root)
    return {"preset": preset.id, "resolved": resolved, "choices": out}


def run_generation(
    prompt: str,
    ckpt_name: Optional[str] = None,
    family: Optional[str] = None,
    *,
    task: str = "text-to-image",
    model_id: Optional[str] = None,
    width: Optional[int] = None,
    height: Optional[int] = None,
    seed: Optional[int] = None,
    license_id: Optional[str] = None,
    org_revenue_usd: Optional[float] = None,
    params_override: Optional[dict] = None,
    negative_extra: str = "",
    service: Optional[GenerationService] = None,
    on_progress: Optional[callable] = None,
    on_cancel: Optional[callable] = None,
    preset: Optional[str] = None,
    tier: Optional[str] = None,
    batch_size: int = 1,
    expected_s: Optional[float] = None,
) -> dict:
    """Generate + persist. Pass an installed ``model_id`` (okuro resolves its
    checkpoint and licence) OR an explicit ``ckpt_name``. ``family`` is
    REFUSED (ValueError): okuro picks no model and builds no graph by family
    (Onboarding v2 P5, owner decision Q2 = A). ``on_progress`` receives live step progress (Gap C). Returns saved paths +
    generation metadata. ``batch_size`` pictures come from one run (one seed).

    The model runs through a REGISTERED workflow (comfy_registry); okuro has
    no built-in graph for any model (Onboarding v2 P5), so a model without
    one is refused (:class:`~okuro.inference.comfy.ComfyNoGraph`). A Module
    run (a Recipe, Quick/Best, levers, a pinned test) goes through Make and
    its generic runner, never through here."""
    if family is not None:
        raise ValueError(
            f"family={family!r} is not an input any more: okuro picks no model and builds "
            "no graph by family — name an installed model_id (or ckpt_name) that has a "
            "registered workflow, or onboard the model in Discoveries")
    lic = {"id": license_id} if license_id else None
    components = None
    # Resolve an installed okuro model unless the caller named a checkpoint.
    if model_id and not ckpt_name:
        resolved = resolve_model(model_id)
        if resolved:
            ckpt_name = resolved["ckpt_name"]
            # the bundle's lineage label: what the licence gate reads
            family = resolved["family"]
            components = resolved.get("components")
            if lic is None and resolved.get("license"):
                lic = resolved["license"]
    if not ckpt_name:
        raise ValueError("no model available: pass an installed model_id or a ckpt_name")
    svc = service or _default_service()
    req = GenerationRequest(
        prompt=prompt, model_id=model_id or ckpt_name, ckpt_name=ckpt_name,
        family=family, task=task, license=lic,
        org_revenue_usd=org_revenue_usd, seed=seed, width=width, height=height,
        params_override=params_override or {}, negative_extra=negative_extra,
        components=components, batch_size=max(1, int(batch_size or 1)),
        expected_s=expected_s)
    out = svc.generate(req, on_progress=on_progress, should_cancel=on_cancel)
    d = _output_dir()
    d.mkdir(parents=True, exist_ok=True)
    paths = []
    for i, img in enumerate(out.images):
        p = _free_path(d, f"gen_{out.seed}_{i}", ".png")
        p.write_bytes(img)
        paths.append(str(p))
    # A video family returns CLIPS. They used to be dropped right here — the
    # facade carried only pictures — so a rendered clip never reached disk or
    # the asset store (p3 M6). Kept beside the pictures, named by container.
    video_paths = []
    for i, clip in enumerate(getattr(out, "videos", None) or []):
        p = _free_path(d, f"gen_{out.seed}_{i}", _video_ext(clip))
        p.write_bytes(clip)
        video_paths.append(str(p))
    paths += video_paths
    plan = out.prompt_plan or {}
    meta = out.meta or {}
    # okuro-produce R3: what the submitted graph executed.
    run_meta = {k: meta[k] for k in ("executed", "graph_sha256") if k in meta}
    result = {
        "paths": paths, "count": len(paths), "seed": out.seed,
        "videos": len(video_paths),
        "workflow_id": out.workflow_id, "license": out.license,
        "prompt_used": plan.get("prompt"), "endpoint": out.endpoint,
        # Feature C — transparency: what actually ran, and how the prompt was shaped.
        "model_id": model_id or ckpt_name, "family": family,
        "preset": preset, "tier": tier,
        "prompt_plan": {
            "syntax": plan.get("syntax"), "prompt": plan.get("prompt"),
            "negative": plan.get("negative"), "notes": plan.get("notes") or [],
        },
        "run_meta": run_meta,
    }
    # Studio write path: index every generated file into the unified media
    # bucket (source=studio) so the Studio + assets UIs read one filestore.
    # Best-effort — a store/index failure must never fail a generation.
    try:
        from okuro.assets import store as _assets_store
        rows = _assets_store.register_studio_output(paths, result)
        # Keep the ids: they are how every consumer should address these bytes.
        # Discarding them forced callers to rebuild a filesystem path from the
        # filename, which only ever finds the generations dir.
        result["asset_ids"] = [r["id"] for r in rows if r.get("id")]
    except Exception as _exc:  # pragma: no cover - defensive
        logger.warning("asset bucket register failed: %s", _exc)
    return result


def _free_path(d: Path, stem: str, ext: str) -> Path:
    """A file name nothing is using yet.

    Results were named by seed alone, so a second generation with the same
    seed — "Make again" on purpose, or two prompts that happen to draw the
    same random seed — OVERWROTE the first result's file, and the first
    result's store row then showed the second picture. A taken name gets a
    counter instead; nothing already on disk is ever replaced.
    """
    p = d / f"{stem}{ext}"
    n = 1
    while p.exists():
        p = d / f"{stem}-{n}{ext}"
        n += 1
    return p


def _video_ext(data: bytes) -> str:
    """Container of a rendered clip, from its magic bytes (ComfyUI's SaveWEBM
    writes WebM/Matroska; SaveVideo may write MP4)."""
    if data[:4] == b"\x1a\x45\xdf\xa3":
        return ".webm"
    if data[4:8] == b"ftyp":
        return ".mp4"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    return ".webm"


def _bucket_wh(params: dict) -> tuple[Optional[int], Optional[int]]:
    """First resolution bucket as (width, height), or (None, None)."""
    buckets = params.get("resolution_buckets") or []
    if not buckets:
        return None, None
    try:
        w, h = (int(x) for x in str(buckets[0]).lower().split("x"))
        return w, h
    except (ValueError, TypeError):
        return None, None


def run_from_cloud_preset(
    prompt: str,
    spec: dict,
    *,
    reference_images: Optional[list] = None,
    literal_text: Optional[str] = None,
    on_progress: Optional[callable] = None,
) -> dict:
    """Cloud-engine generation: a bridge media provider renders the image.

    No GPU, no ComfyUI, no downloaded checkpoint — the provider is a CLI the user
    already installed and signed into. The prompt goes across as plain language
    (no booru tags, no quality prefixes, no negative), because that is what these
    models want; ``style_negative`` is therefore dropped rather than mistranslated
    into a syntax the provider does not accept.

    Returns the same result shape as :func:`run_generation`, so the Studio REST
    layer, the asset bucket and the library are engine-agnostic.
    """
    from okuro.bridge import media
    from okuro.inference import comfy_presets

    pos, _negative_dropped = comfy_presets.apply_style(spec, prompt)
    w, h = _bucket_wh(spec["params"])

    if on_progress:
        on_progress({"phase": "generate", "message": "Sending to the image model…"})
    r = media.generate_image(
        pos, dest_dir=_output_dir(), name=spec["preset"],
        width=w, height=h, reference_images=reference_images,
        literal_text=literal_text,
        on_progress=lambda phase, message, pct: on_progress(
            {"phase": phase, "message": message, "pct": pct}) if on_progress else None,
    )
    result = {
        "paths": r["paths"], "count": r["count"], "seed": None,
        "workflow_id": None, "license": None,
        "prompt_used": r["prompt_used"], "endpoint": r["provider"],
        "model_id": r["provider"], "family": spec["family"],
        "preset": spec["preset"], "tier": spec["tier"],
        "engine": spec["engine"],
        "prompt_plan": {
            "syntax": "natural-language", "prompt": r["prompt_used"],
            "negative": None,
            "notes": [f"Rendered by {r['provider']} (no local GPU used)"]
                     + ([f"aspect ratio {r['aspect_ratio']}"] if r.get("aspect_ratio") else [])
                     + (["edited from a reference image"] if reference_images else [])
                     + ([f'text pinned to "{literal_text.strip()}"'] if (literal_text or "").strip()
                        else (["text suppressed — image renders no text"]
                              if literal_text == "" else [])),
        },
    }
    try:
        from okuro.assets import store as _assets_store
        rows = _assets_store.register_studio_output(r["paths"], result)
        # Same shape as run_generation: the ids a caller files a recipe on
        # (Make's cloud picture route, p5 Q6).
        result["asset_ids"] = [row["id"] for row in rows if row.get("id")]
    except Exception as _exc:  # pragma: no cover - defensive
        logger.warning("asset bucket register failed: %s", _exc)
    return result


def run_from_preset(
    prompt: str,
    preset_id: str,
    *,
    tier: Optional[str] = None,
    model_id: Optional[str] = None,
    ckpt_name: Optional[str] = None,
    seed: Optional[int] = None,
    org_revenue_usd: Optional[float] = None,
    service: Optional[GenerationService] = None,
    on_progress: Optional[callable] = None,
    on_cancel: Optional[callable] = None,
    reference_images: Optional[list] = None,
    literal_text: Optional[str] = None,
) -> dict:
    """Studio entry: generate from an OUTCOME preset + a plain prompt.

    Resolves the preset's CHOICE first (``choice_for``), because the engine is a
    property of the choice, not the style: "Photo" can render on a local
    checkpoint or on the cloud provider, and which one is available decides. Then
    resolves the tier params + style and dispatches on that choice's engine.

    ``model_id``/``ckpt_name`` pin a specific installed model (it runs on its
    registered workflow); without them the style's cloud choice renders — okuro
    curates no local model (Onboarding v2 P5, decision Q2 = A).
    """
    from okuro.inference import comfy_presets

    choice = None
    if not ckpt_name:  # an explicit checkpoint means the caller drives the local path
        choice, resolved = choice_for(preset_id, model_id)
        if resolved and resolved.get("engine") == comfy_presets.ENGINE_CLOUD:
            spec = comfy_presets.resolve(preset_id, tier=tier, choice=choice)
            return run_from_cloud_preset(
                prompt, spec, reference_images=reference_images,
                literal_text=literal_text, on_progress=on_progress)
        if resolved and not model_id:
            model_id = resolved["model_id"]

    spec = comfy_presets.resolve(preset_id, tier=tier, choice=choice)
    pos, neg = comfy_presets.apply_style(spec, prompt)
    params = spec["params"]
    w, h = _bucket_wh(params)
    # a named local model runs on its registered workflow (no family pick)
    result = run_generation(
        pos, ckpt_name=ckpt_name, task=spec["task"],
        model_id=model_id, width=w, height=h, seed=seed,
        org_revenue_usd=org_revenue_usd,
        params_override=params, negative_extra=neg, service=service,
        on_progress=on_progress, on_cancel=on_cancel,
        preset=spec["preset"], tier=spec["tier"])
    result["preset"] = spec["preset"]
    result["tier"] = spec["tier"]
    # this path always rendered locally (a named model on its workflow)
    result["engine"] = comfy_presets.ENGINE_LOCAL
    return result


def workflow_status(model_key: str, task: str = "text-to-image",
                    *, service: Optional[GenerationService] = None) -> dict:
    """UI/agent readiness check: is a ComfyUI workflow registered for this model?"""
    svc = service or _default_service()
    r = svc.readiness(model_key, task)
    return {"model": model_key, "task": task, "ready": r.workflow_ready,
            "workflow_id": r.workflow_id, "reason": r.reason}
