# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Model acquisition — plan + guards + download into the bundle store.
# index:
#   imports
#   class AcquisitionError
#   class AcquisitionPlan
#   def _slug
#   def bundle_id_for
#   def plan
#   def _free_bytes
#   def check_disk / check_credentials / check_fit
#   def select_civitai_file  (the Civitai adapter's default pick)
#   def pull
#   --- one servable bundle, whichever way the bytes arrived ---
#   def capability_for / def unit_files / def _link_files
#   def materialize_bundle   (ingest + manifest; shared by pull, pull_model, adopt)
#   def bundle_for_store_path (bundle whose files/ are symlinks to a store unit)
#   --- P6: the store-aware pull ---
#   def bucket_for / class Destination / def pick_store / def destination_for
#   def headroom_warn_gb / class Headroom / def headroom_for
#   def results_urls / def results_for
#   def resolve_files        (what a pull would fetch, with sizes)
#   def register_unit        (scoped scan -> lineage -> fit)
#   def pull_model           (the one call CLI / API / MCP all render)
#   def _bundle_after_pull   (pull_model -> servable bundle)
#   def adopt_path           (a model already on disk -> the same bundle;
#                             own=True: the user's own engine)
#   def image_companions     (encoders + VAE a tested engine of the family shares)
#   def adopt_components     (a multi-file model by role: files on disk -> one bundle)
# AGENT_HEADER_END -->
"""Acquire a catalog entry into the bundle store: resolve a variant, run
pre-flight guards (disk / credential / fit), download resumably, verify, and
materialize a bundle.

Model-agnostic: works for any CatalogEntry regardless of source or modality.
Every pull runs on one seam (``ai_models.sources``): the source adapter lists
the release, picks or matches the files (:func:`resolve_files`), and fetches
them (:func:`_download_to`); :func:`verify_landed` checks each against the
digest its source publishes. The byte transfer sits behind the adapter, so the
plan + guard orchestration is unit-tested without multi-GB live pulls.
"""

from __future__ import annotations

import contextlib
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional

from okuro.units import gb_of, gb_text

from .bundle import Bundle, BundleFile, bundles_root, write_bundle
from .catalog import CatalogEntry, CatalogFormat
from .credentials import resolve_token

# fraction of a variant's estimated VRAM the box should have to run it well
_FIT_SAFETY = 0.9
# extra headroom over raw download size before we allow a pull
_DISK_HEADROOM = 1.15


class AcquisitionError(Exception):
    """A pre-flight guard failed; message is user-actionable.

    Typed where it is raised (``okuro.jobs.failure``): ``error_class``
    ``permanent`` (the same call fails the same way on every retry) or
    ``transient``, with its ``error_cause``. None = not typed — the job's
    verdict then falls back to the failure module's text rules."""

    error_class: Optional[str] = None
    error_cause: str = ""

    def __init__(self, msg: str = "", *, error_class: Optional[str] = None,
                 error_cause: str = "") -> None:
        super().__init__(msg)
        if error_class:
            self.error_class = error_class
        if error_cause:
            self.error_cause = error_cause

    @property
    def reason(self) -> str:
        return str(self)


class FileRefError(AcquisitionError):
    """A file reference that names no file the source lists, or several that
    would land on the same path (``sources.select``): the args must change,
    so no retry can help."""

    error_class = "permanent"
    error_cause = "invalid_args"


class IntegrityError(AcquisitionError):
    """A landed file whose sha256 differs from the one its source publishes:
    the source serves other bytes than it lists, so the same pull fails the
    same way again. The file is kept for inspection under ``<name>.unverified``
    (never where a runtime loads it); ``rows`` is the pull's integrity record."""

    error_class = "permanent"
    error_cause = "integrity"

    def __init__(self, msg: str = "", *, rows: Optional[list] = None) -> None:
        super().__init__(msg)
        self.rows = list(rows or [])


#: the suffix a file that failed its digest is kept under (nothing loads it)
UNVERIFIED_SUFFIX = ".unverified"


def sha256_of(path: Path) -> str:
    import hashlib

    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def keep_unverified(path: Path) -> Path:
    """Move a file that failed its digest aside, kept for inspection."""
    kept = Path(path).with_name(Path(path).name + UNVERIFIED_SUFFIX)
    Path(path).replace(kept)
    return kept


def verify_landed(picked: Iterable, dest: Path, *, source: str = "the source",
                  digest_fn: Optional[Callable[[Path], str]] = None) -> list[dict]:
    """THE integrity check of a pull, every source the same way: each file
    the resolver picked (``sources.ListedFile``, carrying the digest its
    source publishes) is read where it landed and compared. One row per
    file — ``{ref, local, sha256, source_sha256, verified, why}``. A file
    whose source publishes no digest is recorded unverified with that reason
    (its digest is not computed here; the caller records one). A mismatch
    moves the file to ``<name>.unverified`` (``kept``) and raises
    :class:`IntegrityError` — typed permanent — after every file is read."""
    rows: list[dict] = []
    bad: list[dict] = []
    for f in picked:
        local = str(getattr(f, "local", "") or f.ref)
        path = Path(dest) / local
        want = (str(getattr(f, "sha256", "") or "").strip().lower()) or None
        row = {"ref": f.ref, "local": local, "sha256": None, "source_sha256": want,
               "verified": False, "why": ""}
        if not path.is_file():
            row["why"] = f"not on disk after the download ({path})"
        elif want is None:
            row["why"] = f"{source} publishes no sha256 for this file — nothing to verify against"
        else:
            row["sha256"] = got = (digest_fn or sha256_of)(path)
            if got == want:
                row.update(verified=True, why=f"matches the sha256 {source} publishes")
            else:
                kept = keep_unverified(path)
                row.update(kept=str(kept), why=(
                    f"does not match the sha256 {source} publishes (expected {want[:12]}…, "
                    f"got {got[:12]}…) — kept for inspection at {kept}"))
                bad.append(row)
        rows.append(row)
    if bad:
        raise IntegrityError(
            "; ".join(f"{r['ref']} {r['why']}" for r in bad)
            + " — the source serves other bytes than it lists; a retry fetches the same",
            rows=rows)
    return rows


#: a downloaded file with one of these suffixes is weights, else config
_ROLE_WEIGHTS_EXT = (".safetensors", ".gguf", ".bin", ".ckpt", ".pt")


@dataclass
class AcquisitionPlan:
    entry: CatalogEntry
    variant: CatalogFormat
    bundle_id: str
    est_size_gb: float
    credential_required: Optional[str] = None
    warnings: list[str] = field(default_factory=list)


def _slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return s or "model"


def bundle_id_for(entry: CatalogEntry, variant: CatalogFormat) -> str:
    """Deterministic bundle id: <modality>.<slug>.<quant|precision|format>."""
    qualifier = variant.quant or variant.precision or variant.format or "default"
    name = entry.display_name or entry.catalog_id.split(":")[-1]
    return f"{entry.modality}.{_slug(name)}.{_slug(qualifier)}"


def plan(entry: CatalogEntry, variant: Optional[CatalogFormat] = None, *,
         file: Optional[str] = None) -> AcquisitionPlan:
    """Resolve the variant (default = smallest runnable) and size the pull.

    A variant with no known VRAM footprint is still acquirable: fit is a soft
    guard (``check_fit`` warns, never refuses), and picture / 3D / depth
    models rarely publish a VRAM figure. Same fallback as ``adopt_components``.
    An entry that lists no variant at all is acquirable when the caller names
    the exact ``file`` (e.g. a Comfy-Org repack in a sub-folder): the file's
    extension is its format; its size comes from ``resolve_files``.
    """
    variant = variant or entry.best_runnable_format or (
        entry.formats[0] if entry.formats else None)
    if variant is None and file and "." in file and not any(c in file for c in "*?["):
        variant = CatalogFormat(format=file.rsplit(".", 1)[1].lower())
    if variant is None:
        raise AcquisitionError(
            f"{entry.catalog_id}: the catalog lists no downloadable variant.",
            error_class="permanent", error_cause="not_acquirable")
    est = variant.size_gb if variant.size_gb else variant.min_vram_gb
    return AcquisitionPlan(
        entry=entry,
        variant=variant,
        bundle_id=bundle_id_for(entry, variant),
        est_size_gb=round(est or 0.0, 2),
        credential_required=entry.credential_required,
    )


def _free_bytes(path: Path) -> int:
    """Free bytes on the fs holding ``path`` (walk up to an existing parent)."""
    p = path
    while not p.exists() and p != p.parent:
        p = p.parent
    return shutil.disk_usage(p).free


def check_disk(plan: AcquisitionPlan, root: Optional[Path] = None) -> None:
    base = root or bundles_root()
    required = int(plan.est_size_gb * (1024 ** 3) * _DISK_HEADROOM)
    free = _free_bytes(base)
    if plan.est_size_gb > 0 and free < required:
        raise AcquisitionError(
            f"Insufficient disk for {plan.bundle_id}: need "
            f"~{required / 1024**3:.1f} GB (incl headroom), "
            f"{free / 1024**3:.1f} GB free at {base}."
        )


def check_credentials(plan: AcquisitionPlan, storage=None) -> None:
    if plan.credential_required and not resolve_token(plan.credential_required, storage):
        raise AcquisitionError(
            f"{plan.entry.catalog_id} is gated: a '{plan.credential_required}' "
            f"token is required. Add it to the keyring, then retry.",
            error_class="permanent", error_cause="credential")


def check_fit(plan: AcquisitionPlan, detection: Optional[dict]) -> None:
    """Soft guard — appends a warning (never raises) if the box is tight."""
    if not detection:
        return
    from .catalog import usable_vram_gb

    tier = usable_vram_gb(detection)
    need = plan.variant.min_vram_gb
    if need > 0 and tier > 0 and need > tier * _FIT_SAFETY:
        plan.warnings.append(
            f"{plan.bundle_id} needs ~{need:.0f} GB VRAM; usable non-display "
            f"GPU has {tier:.0f} GB — expect CPU offload or OOM."
        )


# Quant preference when a GGUF repo ships many and the variant names none.
# Q4_K_M is the quality/size sweet spot for a mid-size model and fits every
# tier we serve; larger quants follow for boxes with headroom.
_GGUF_QUANT_PREFERENCE = (
    "Q4_K_M", "Q5_K_M", "Q4_K_S", "Q5_K_S", "Q6_K", "Q8_0",
    "Q3_K_M", "Q3_K_L", "Q3_K_S", "Q2_K",
)
_QUANT_RE = re.compile(r"(IQ\d+_[A-Z0-9]+|Q\d+_[A-Z0-9_]+K?[A-Z]*|Q\d+_\d+|F16|BF16|F32)", re.I)

#: The file set a TTS pull fetches from a HuggingFace repo: weights in any of
#: the TTS-relevant formats (ONNX / safetensors / pt), the voice-bank ``.bin``,
#: and the config/tokenizer that describe them. Broad but bounded — a voice
#: model is small — and the servable set the ingest + qualifier then read.
_TTS_PULL_PATTERNS = ("*.onnx", "*.safetensors", "*.bin", "*.pt", "*.pth",
                      "*.json", "*.model", "*.txt")


def _quant_of(filename: str) -> Optional[str]:
    """Extract the quant token from a GGUF filename, e.g. ...-Q4_K_M.gguf → Q4_K_M."""
    m = _QUANT_RE.search(filename)
    return m.group(1).upper() if m else None


def select_gguf_patterns(gguf_files: list[str], preferred: Optional[str] = None) -> list[str]:
    """Choose the allow_patterns that fetch exactly ONE quant from a repo.

    A multi-quant GGUF repo (unsloth ships ~15) must not be pulled wholesale —
    that is 100GB+ of quants we will never load. Prefer ``preferred`` (the
    catalog variant's quant), else the first available from the preference
    order; return a glob that also captures shard files (``*-00001-of-000NN``)
    and naturally excludes vision ``mmproj-*`` projectors.
    """
    ggufs = [f for f in gguf_files if f.lower().endswith(".gguf")]
    if not ggufs:
        return ["*.gguf"]
    avail: dict[str, list[str]] = {}
    for f in ggufs:
        q = _quant_of(Path(f).name)
        if q:
            avail.setdefault(q, []).append(f)
    order = ([preferred.upper()] if preferred else []) + list(_GGUF_QUANT_PREFERENCE)
    for q in order:
        if q and q in avail:
            return [f"*{q}*.gguf"]
    # No recognizable quant token (single unlabeled .gguf repo) — take it all;
    # if there are several, take the smallest by name to avoid a blind bulk pull.
    if len(ggufs) == 1:
        return ["*.gguf"]
    return [f"*{Path(sorted(ggufs)[0]).name}"]


def select_image_checkpoint(repo_files: list[str]) -> Optional[str]:
    """Pick the single all-in-one diffusion checkpoint from a HF repo listing.

    Image repos often ship BOTH a root-level all-in-one ``.safetensors`` (what
    ComfyUI's CheckpointLoaderSimple loads) AND a diffusers split
    (``unet/…``, ``vae/…``, ``text_encoder/…`` sub-files). Downloading the whole
    tree yields an ambiguous multi-file bundle; this selects the one all-in-one
    file so the pull produces a clean checkpoint. Prefers root-level files,
    excludes component/aux weights, and de-prioritises guided/refiner/inpaint
    variants. Returns None when the repo has no usable single-file checkpoint.
    """
    st = [f for f in repo_files if f.lower().endswith(".safetensors")]
    pool = [f for f in st if "/" not in f] or st
    aux = ("vae", "text_encoder", "encoder", "unet", "tokenizer", "controlnet")
    main = [f for f in pool if not any(k in f.lower() for k in aux)] or pool

    def key(f: str) -> tuple:
        low = f.lower()
        penalty = sum(k in low for k in ("guided", "refiner", "inpaint", "turbo"))
        return (penalty, len(f))

    return sorted(main, key=key)[0] if main else None


def _select_one_vae(vaes: list[str]) -> Optional[str]:
    """The single VAE file to fetch — a root-level one wins, else the shortest."""
    if not vaes:
        return None
    root = [v for v in vaes if "/" not in v]
    pool = root or vaes
    return sorted(pool, key=lambda v: (len(v), v))[0]


def select_image_components(repo_files: list[str]) -> Optional[dict]:
    """Resolve a SPLIT-weight image repo to the component file set + roles.

    An image model can ship its diffusion model, text encoder(s) and VAE as
    SEPARATE files (Flux, SD3.5) rather than one all-in-one checkpoint. Then a
    single-file pull assembles nothing servable — the encoders never arrive.
    This picks the whole component set and tags each file's role, so the pull
    lands ONE bundle ``gen_tools.resolve_model`` reads as ``components``.

    Returns ``None`` when the repo has a clean single all-in-one checkpoint (the
    caller then uses :func:`select_image_checkpoint`) — the trigger is the
    presence of NAMED comfy text encoders (``clip_l``/``clip_g``/``t5xxl``/…),
    NOT a diffusers ``text_encoder/`` folder that all-in-one SDXL repos also
    ship. Encoders present but no diffusion model file to pair them with is a
    WARNING (``warnings``, ``model`` None), never a refusal (W7): "a split
    model needs its denoiser" is an okuro prior, and a pull of a repo that
    ships only the components is a normal file-by-file onboarding step.
    """
    st = [f for f in repo_files if f.lower().endswith(_DIFFUSION_SUFFIXES)]
    if not st:
        return None
    named_encoders = [f for f in st
                      if _name_tokens(Path(f).name.lower()) & set(_ENCODER_NAME_TOKENS)]
    if not named_encoders:
        return None                       # no split encoders → single all-in-one

    roles = {f: _diffusion_component_role(f) for f in st}
    encoders = sorted(f for f, r in roles.items() if r == "text_encoder")
    vaes = [f for f, r in roles.items() if r == "vae"]
    models = [f for f, r in roles.items() if r is None]

    model = select_image_checkpoint(models) if models else None
    vae = _select_one_vae(vaes)
    warnings: list[str] = []
    if model is None:
        names = ", ".join(sorted(Path(e).name for e in encoders))
        warnings.append(
            f"no diffusion model file in this repo: it ships text encoders ({names}) "
            f"but no primary checkpoint — the model file has to come from another "
            f"pull before it can run")
    picked = ([model] if model else []) + encoders + ([vae] if vae else [])
    role_map = {model: "weights"} if model else {}
    role_map.update({e: "text_encoder" for e in encoders})
    if vae:
        role_map[vae] = "vae"
    why = ((f"split-weight image model: the diffusion model ({Path(model).name}) "
            if model else "split-weight image components (no diffusion model here) ")
           + f"plus {len(encoders)} named text encoder(s)"
           f"{' + VAE' if vae else ' (VAE baked into the model)'}, each "
           f"role-tagged for the component graph")
    return {"patterns": picked, "roles": role_map, "model": model,
            "encoders": encoders, "vae": vae, "why": why, "warnings": warnings}


def select_civitai_file(files: list[dict], variant: CatalogFormat) -> Optional[dict]:
    """Pick which version file to download.

    Prefer the version's ``primary`` file; if the variant names a format,
    prefer a file whose metadata format matches; else the first file.
    """
    if not files:
        return None
    if variant and variant.format:
        fmt = variant.format.lower()
        for f in files:
            if ((f.get("metadata") or {}).get("format") or "").lower() == fmt:
                return f
    for f in files:
        if f.get("primary"):
            return f
    return files[0]


def pull(
    entry: CatalogEntry,
    variant: Optional[CatalogFormat] = None,
    *,
    root: Optional[Path] = None,
    storage=None,
    detection: Optional[dict] = None,
    allow_oversize: bool = False,
    progress_cb: Optional[Callable[[dict], None]] = None,
    lister: Optional[Callable[[], list[dict]]] = None,
    record_fetcher: Optional[Callable[[], object]] = None,
) -> Bundle:
    """Acquire an entry into the bundle store; returns the materialized Bundle.

    Order: plan → credential guard → disk guard → soft fit guard → the file
    list → download → integrity → materialize (write_bundle). Guards raise
    AcquisitionError with actionable messages before any bytes move.

    The files are the SAME seam every store pull runs on: the source
    adapter's listing and default pick (:func:`resolve_files`), its download
    (:func:`_download_to`), the one integrity check (:func:`verify_landed`) —
    no per-source picker or downloader here. Bundle file names are the
    resolved files' landing paths, RELATIVE to ``files/`` (a split model keeps
    its ``text_encoders/`` / ``vae/`` layout). ``lister`` / ``record_fetcher``
    inject the listing, as in :func:`pull_model`.

    ``progress_cb`` (optional) is called ~1×/s with
    ``{"downloaded_bytes", "total_bytes"}`` during the download, by polling the
    bundle's files dir against the listed total (the plan's estimate when the
    source lists no size).
    """
    base = Path(root) if root is not None else bundles_root()
    acq = plan(entry, variant)

    check_credentials(acq, storage)
    check_disk(acq, base)
    check_fit(acq, detection)
    if acq.warnings and not allow_oversize:
        raise AcquisitionError(" ; ".join(acq.warnings) + " (pass allow_oversize=True to force)")

    resolved = resolve_files(entry, acq.variant, storage=storage, lister=lister,
                             record_fetcher=record_fetcher)
    files_dir = base / acq.bundle_id / "files"
    total_bytes = resolved.total_bytes or int((acq.est_size_gb or 0) * (1024 ** 3))

    stop = None
    if progress_cb is not None:
        import threading

        stop = threading.Event()

        def _poll() -> None:
            while not stop.is_set():
                try:
                    dl = sum(
                        f.stat().st_size
                        for f in files_dir.rglob("*")
                        if f.is_file()
                    )
                    progress_cb({"downloaded_bytes": dl, "total_bytes": total_bytes})
                except Exception:  # noqa: BLE001 — progress is best-effort
                    pass
                stop.wait(1.0)

        threading.Thread(target=_poll, name="pull-progress", daemon=True).start()

    try:
        _download_to(entry, acq.variant, files_dir, resolved, storage)
    finally:
        if stop is not None:
            stop.set()
    verify_landed(resolved.picked, files_dir, source=entry.source)
    files = []
    for f in resolved.picked:
        local = f.local or f.ref
        at = files_dir / local
        if at.is_file():
            files.append(BundleFile(name=local, role=_role_for(local),
                                    size_bytes=at.stat().st_size))

    if progress_cb is not None:  # final authoritative 100% tick
        actual = sum(f.size_bytes for f in files)
        progress_cb({"downloaded_bytes": actual, "total_bytes": total_bytes or actual})

    bundle = _bundle_from_entry(entry, acq.variant, acq.bundle_id,
                                base / acq.bundle_id, files)
    return materialize_bundle(bundle, entry=entry, storage=storage, root=base)


# ---------------------------------------------------------------------------
# One servable bundle, whichever way the bytes arrived
#
# ``pull`` downloads straight into ``<bundle>/files``; ``pull_model`` downloads
# into a declared model store and ``adopt_path`` finds a model already there.
# All three end in :func:`materialize_bundle`, so a model okuro downloaded is a
# model okuro can serve — the engine (inference/engine.py) and the Studio read
# bundles and nothing else.
# ---------------------------------------------------------------------------

#: modality -> the capability a bundle is served as, when the modality alone
#: decides it.
_CAPABILITY_FOR = {"text": "llm", "image": "image", "audio": "tts",
                   "vision": "vlm", "video": "video", "embedding": "embed",
                   "3d": "3d"}

#: (modality, task) -> capability, where one modality holds several kinds of
#: model. ``audio`` is the case that forced it: a text-to-audio MUSIC generator
#: and a speech RECOGNISER were both filed as ``tts`` (and then refused by the
#: TTS asset guard, or worse, offered as a voice). The task comes from the
#: catalog's HF pipeline map (catalog._HF_PIPELINE_MAP), so this is one row per
#: pipeline kind, never a model name.
_CAPABILITY_FOR_TASK = {
    ("audio", "music"): "music",
    ("audio", "stt"): "stt",
    ("audio", "audio-to-audio"): "audio",
    ("vision", "captioning"): "vlm",
    ("vision", "vqa"): "vlm",
}

#: Capabilities a store pull turns into a bundle. The bundle store is the ONE
#: registry of what okuro can run (or will be able to run): text/vision through
#: the engine runner, image and video through ComfyUI, speech through the voice
#: resolver, and music as its own kind (no pipeline yet — it is registered so
#: the Compose ability can see it, and it is never mistaken for a voice).
BUNDLED_CAPABILITIES = ("llm", "vlm", "image", "video", "tts", "music", "3d")

#: Kept for callers that still ask by modality: every modality whose DEFAULT
#: capability is bundled.
SERVABLE_MODALITIES = tuple(m for m, c in _CAPABILITY_FOR.items()
                            if c in BUNDLED_CAPABILITIES)

_WEIGHT_SUFFIXES = (".gguf", ".safetensors", ".bin", ".ckpt", ".pt", ".pth", ".onnx")
_DIFFUSION_SUFFIXES = (".safetensors", ".sft")
_SHARD_RE = re.compile(r"^(?P<stem>.+)-(?P<idx>\d{5})-of-(?P<n>\d{5})(?P<ext>\.[A-Za-z0-9]+)$")

#: Named ComfyUI text-encoder files — the SIGNAL that an image model is served
#: from split components (Flux/SD3.5), and distinct from a diffusers
#: ``text_encoder/model.safetensors`` folder that all-in-one SDXL repos also
#: ship: the encoder's identity is in the name (clip_l / clip_g / t5xxl / …),
#: not just the folder. Deriving the role from the filename is what lets a
#: multi-repo download assemble without a per-model table (DP10).
_ENCODER_NAME_TOKENS = ("clip_l", "clip_g", "clip_vision", "t5xxl", "t5", "umt5")
#: Broader tokens for role-tagging a file already known to belong to a split
#: image bundle (a plain ``clip`` / ``text_encoder`` counts here).
_TEXT_ENCODER_ROLE_TOKENS = _ENCODER_NAME_TOKENS + ("clip", "text_encoder", "textencoder")

#: Filename tokens that mark a TTS VOICE/SPEAKER asset — the voice roster the
#: weights render (Kokoro's ``voices-v1.0.bin``, speaker-embedding files), NOT
#: the model weights themselves. Read from the name so a TTS download assembles
#: without a per-model table (DP10), the same way a diffusion component's role is.
_VOICE_ASSET_TOKENS = {"voices", "voice", "speaker", "speakers", "spk"}


def capability_for(modality: Optional[str], task: Optional[str] = None) -> str:
    """The bundle capability a modality (and task) is served as.

    ``text`` -> ``llm``; ``audio`` + task ``music`` -> ``music`` (not ``tts``);
    ``vision`` -> ``vlm``. An unknown modality passes through unchanged.
    """
    m = modality or "text"
    if task and (m, task) in _CAPABILITY_FOR_TASK:
        return _CAPABILITY_FOR_TASK[(m, task)]
    return _CAPABILITY_FOR.get(m, m)


def _name_tokens(low_name: str) -> set[str]:
    """The alphanumeric tokens of a filename's stem (``clip_l.sft`` → {clip, l})."""
    stem = low_name
    for suf in _WEIGHT_SUFFIXES:
        if stem.endswith(suf):
            stem = stem[: -len(suf)]
            break
    return {t for t in re.split(r"[^a-z0-9]+", stem) if t}


def _diffusion_component_role(name: str) -> Optional[str]:
    """``vae`` / ``text_encoder`` / ``audio_encoder`` for a split-weight
    diffusion file, else None.

    DATA-driven, no model hardcoded — the role a component file fills is read
    from its own name and parent dir the same way ComfyUI's loaders pick a
    file. Only ``.safetensors``/``.sft`` weights qualify (a GGUF is never a
    diffusion component), so this never touches an LLM bundle's files. ``None``
    means "the primary diffusion model (UNET) or an all-in-one checkpoint".
    """
    low = str(name).lower()
    if not low.endswith(_DIFFUSION_SUFFIXES):
        return None
    parent = Path(low).parent.name
    base = Path(low).name
    tokens = _name_tokens(base)
    # A diffusers-style unit names each part by its FOLDER and gives every
    # file the same generic name (``music_dcae_f8c8/diffusion_pytorch_model``,
    # ``umt5-base/model``): the folder's tokens say the role. Without them a
    # music model's decoder, vocoder and text encoder each looked like a model
    # of their own and adoption refused the unit (p7).
    ptokens = set(re.split(r"[^a-z0-9]+", parent)) - {""}
    # Audio encoder (Wan S2V's wav2vec2): a conditioning component that lives
    # beside the diffusion model, never the primary. Counted as weights it made
    # the unit look like TWO models and adoption refused it.
    if parent.startswith("audio_encoder") or "wav2vec2" in tokens:
        return "audio_encoder"
    # LoRA: an adapter ON a model, never the model. Counted as weights, a lone
    # LoRA pull became a bundle of its own — an orphan nothing can run (M2).
    if "lora" in tokens or parent in ("lora", "loras") or ptokens & {"lora", "loras"}:
        return "lora"
    # Vocoder: turns a music model's spectrogram into sound — a decoder part.
    if "vocoder" in tokens or "vocoder" in ptokens:
        return "vocoder"
    # VAE: 'vae' as a dir or a name token, or Flux's bare 'ae.safetensors'; a
    # deep-compression autoencoder ('dcae') is one too.
    if (parent == "vae" or "vae" in tokens or tokens == {"ae"}
            or "vae" in ptokens or "dcae" in ptokens or "dcae" in tokens):
        return "vae"
    # Text encoder: a NAMED comfy encoder (clip_l/clip_g/t5xxl/…), a bare
    # 'clip', a diffusers text_encoder* folder, or a folder named for one.
    if ((tokens & set(_TEXT_ENCODER_ROLE_TOKENS)) or parent.startswith("text_encoder")
            or (ptokens & set(_ENCODER_NAME_TOKENS))):
        return "text_encoder"
    return None


def _voice_asset_role(name: str) -> Optional[str]:
    """``voices`` when a file is a TTS voice/speaker asset (by name), else None.

    A voice BANK (Kokoro's ``voices-v1.0.bin``) or a speaker-embedding file is
    the roster the weights render, not the weights — even when it shares a
    weights suffix. The primary weights (``kokoro-v1.0.onnx``,
    ``model.safetensors``) carry no such token and stay ``weights``.
    """
    if _name_tokens(Path(name).name.lower()) & _VOICE_ASSET_TOKENS:
        return "voices"
    return None


def _role_for(name: str) -> str:
    """A linked file's bundle role, from its name (and parent dir).

    A vision projector (``mmproj-*.gguf``) is NOT weights: the engine loads
    the first weights-role ``.gguf`` by name, and ``mmproj-`` sorts before a
    lower-case model name. A split-weight image model's VAE and text-encoder
    files carry their own roles so ``gen_tools.resolve_model`` can assemble the
    component graph; a TTS voice bank is tagged ``voices``; everything else
    weighty is ``weights`` (the primary model).
    """
    low = Path(name).name.lower()
    if low.startswith("mmproj"):
        return "projector"
    voice = _voice_asset_role(name)
    if low.endswith(_WEIGHT_SUFFIXES):
        # A voice bank shares a weights suffix (.bin) but is not the model.
        return voice or _diffusion_component_role(name) or "weights"
    if low.endswith(".jinja"):
        return "template"
    if voice:
        return voice
    return "config"


def unit_files(path: Path) -> dict[str, Path]:
    """``{name-inside-files/: absolute source}`` for one store file or dir.

    A file brings its shard siblings (``-00001-of-00003``), because
    llama-server opens the rest of a split GGUF next to the first shard. A
    directory brings every regular file below it except hidden paths —
    ``snapshot_download`` keeps its ``.cache/huggingface`` bookkeeping there.
    """
    path = Path(path)
    if path.is_file():
        out = {path.name: path}
        m = _SHARD_RE.match(path.name)
        if m:
            for sib in sorted(path.parent.iterdir()):
                s = _SHARD_RE.match(sib.name)
                if (s and sib.is_file() and s["stem"] == m["stem"]
                        and s["n"] == m["n"] and s["ext"] == m["ext"]):
                    out[sib.name] = sib
        return out
    out: dict[str, Path] = {}
    if not path.is_dir():
        return out
    for f in sorted(path.rglob("*")):
        rel = f.relative_to(path)
        if any(part.startswith(".") for part in rel.parts) or not f.is_file():
            continue
        out[str(rel)] = f
    return out


def _link_files(files_dir: Path, link: dict[str, Path],
                roles: Optional[dict[str, str]] = None) -> list[BundleFile]:
    """Symlink each source into ``files_dir`` — never a copy of the weights.

    Idempotent: a link already pointing at its source is kept, one pointing
    elsewhere is re-pointed, and a REAL file already at that name is left
    alone (it is someone's data, and it is what the engine will load).
    ``roles`` names a file's role explicitly (a multi-component model:
    ``unet_high``, ``lora_low`` …); otherwise it is read from the name.
    """
    out: list[BundleFile] = []
    for name, src in link.items():
        src = Path(src).absolute()
        dst = files_dir / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.is_symlink():
            if os.readlink(dst) != str(src):
                dst.unlink()
                os.symlink(src, dst)
        elif dst.exists():
            log.info("bundle file %s is a real file — left in place, not linked", dst)
        else:
            os.symlink(src, dst)
        try:
            size = dst.stat().st_size
        except OSError:
            size = 0
        out.append(BundleFile(name=name, role=(roles or {}).get(name) or _role_for(name),
                              size_bytes=size))
    return out


def _merge_existing(bundle: Bundle, existing: Bundle) -> None:
    """Carry what a person (or a measurement) put in the manifest forward.

    Re-materializing recomputes everything okuro derives; it must not throw
    away a hand-set engine flag, a measured VRAM figure, a qualification or a
    file someone added. Derived engine_args win on the keys okuro sets.
    """
    bundle.engine_args = {**(existing.engine_args or {}), **(bundle.engine_args or {})}
    if bundle.vram_estimate_gb is None:
        bundle.vram_estimate_gb = existing.vram_estimate_gb
    if bundle.qualification is None:
        bundle.qualification = existing.qualification
    if not bundle.license:
        bundle.license = existing.license
    bundle.source = {**(existing.source or {}), **(bundle.source or {})}
    have = {f.name for f in bundle.files}
    for f in existing.files:
        if f.name not in have and (bundle.path / "files" / f.name).exists():
            bundle.files.append(f)


def materialize_bundle(bundle: Bundle, *, link: Optional[dict[str, Path]] = None,
                       entry: Optional[CatalogEntry] = None, storage=None,
                       root: Optional[Path] = None, hooks=None,
                       queue: bool = True,
                       roles: Optional[dict[str, str]] = None) -> Bundle:
    """Make ``bundle`` servable on disk and return it.

    ``link`` maps names inside ``files/`` to the store files they point at;
    without it the files are already in ``files/`` (``pull``'s download).
    Then: ingest the prompting block from the weights (offline), build the
    serving recipe (a GGUF LLM whose template cannot do tools gets its
    upstream template; MTP heads get ``spec-type draft-mtp``), merge anything
    a previous manifest carried, queue an LLM for activation (``qualification
    .state = pending`` unless already activated), write ``bundle.json``.
    ``hooks`` is an ``ingest.RecipeHooks`` — the network and engine probe, for
    tests. ``queue=False`` writes the bundle without queueing its test (a bulk
    adopt whose tests are run deliberately, one at a time).

    The first materialize of an id stamps ``source.pulled_at`` ("added on");
    a re-run keeps the original date.

    Idempotent — re-running on the same id re-points the links and rewrites
    the manifest; it never copies or duplicates a weight file.
    """
    from .bundle import load_bundle

    from .completeness import missing_parts, role_kind

    base = Path(root) if root is not None else bundles_root()
    target = base / bundle.id
    files_dir = target / "files"
    existing = load_bundle(target)

    # A bundle is a MODEL: without a weights file there is nothing to run, and
    # writing one anyway is how a lone text encoder or LoRA became an orphan
    # bundle (M2). Checked before anything is created on disk; the files an
    # earlier materialize linked count (a file-by-file pull adds to them).
    incoming = ([BundleFile(name=n, role=(roles or {}).get(n) or _role_for(n))
                 for n in link] if link else list(bundle.files))
    earlier = [f for f in (existing.files if existing is not None else [])
               if (files_dir / f.name).exists()]
    if not any(role_kind(f.role) == "weights" for f in incoming + earlier):
        raise AcquisitionError(
            f"{bundle.id}: no weights file among "
            f"{', '.join(f.name for f in incoming) or 'the files'} — nothing to make "
            f"a bundle of; the files stay where they landed")

    files_dir.mkdir(parents=True, exist_ok=True)
    bundle.path = target
    if link:
        bundle.files = _link_files(files_dir, link, roles)
    if not bundle.engine:
        # Every pull and adopt ends here, so the engine is decided here for a
        # bundle no catalog variant named one for (a Try's grouped bundle, a
        # pull of a file the catalog lists no variant for) — before the
        # serving recipe, whose llama-server flags depend on it.
        from .bundle import default_engine

        bundle.engine = default_engine(bundle.format, bundle.capability)

    # Ingest the model's prompting manual from the artifact itself (offline,
    # from GGUF metadata). Best-effort: a pull must not fail on it.
    try:
        from .ingest import build_prompting_block

        block = build_prompting_block(bundle, entry=entry, storage=storage)
        if block:
            bundle.prompting = block
            if bundle.context_length is None:
                bundle.context_length = block.get("constraints", {}).get("context_length")
    except Exception as exc:  # pragma: no cover - defensive
        log.warning("ingest failed for %s: %s", bundle.id, exc)

    if (bundle.prompting and bundle.capability in ("llm", "vlm")
            and (bundle.format or "").lower() == "gguf"):
        try:
            _apply_serving_recipe(bundle, files_dir, entry=entry,
                                  existing=existing, hooks=hooks,
                                  storage=storage)
        except Exception as exc:  # noqa: BLE001 — a recipe never fails a pull
            log.warning("serving recipe failed for %s: %s", bundle.id, exc)

    if existing is not None:
        _merge_existing(bundle, existing)
    if not (bundle.source or {}).get("pulled_at"):
        from .bundle import stamp_pulled_at

        stamp_pulled_at(bundle)
    # W7: completeness rules ("a video model is split: denoiser + text encoder
    # + VAE", "an ONNX voice engine reads a voice bank", shard k of n) are
    # okuro PRIORS. They WARN — recorded on the manifest as ``source.missing``
    # and said by every surface — and never refuse: a file-by-file pull lands
    # the denoiser first and its encoder later, and the bundle grows with each
    # file. Read after the merge, so the files an earlier pull linked count.
    missing = missing_parts(bundle)
    bundle.source = dict(bundle.source or {})
    if missing:
        bundle.source["missing"] = missing
        log.warning("%s: incomplete so far — %s", bundle.id, "; ".join(missing))
    else:
        bundle.source.pop("missing", None)
    # Activation is automatic (owner decision 2026-09-22) and this is the one
    # function every pull and adopt ends in. Queue, never run: a pull answers
    # now, and the daemon task ``local-model-activation`` starts, smoke-tests,
    # measures and stops the engine when a servable GPU can admit it. A bundle
    # with a part still missing is not queued: its test would only stamp the
    # gap as a failure; the pull that brings the part queues it.
    try:
        from okuro.inference.activation import queue_activation

        if queue and not missing:
            queue_activation(bundle)
    except Exception as exc:  # noqa: BLE001 — queueing never fails a pull
        log.warning("activation not queued for %s: %s", bundle.id, exc)
    write_bundle(bundle, root=base)
    return bundle


def _source_repo(bundle: Bundle, entry: Optional[CatalogEntry]) -> Optional[str]:
    """The repo the chat-template repair reads for these weights — the one
    they were published in, where their source has such a repo
    (``Source.chat_template_repo``), else None."""
    from . import sources as S

    if entry is not None:
        src = S.adapter(entry.source)
        if src is not None:
            repo = src.chat_template_repo(src.repo_of(entry))
            if repo:
                return repo
    cid = str((bundle.source or {}).get("catalog_id") or "")
    src = S.source_of(cid)
    return src.chat_template_repo(cid.split(":", 1)[1]) if src is not None and ":" in cid \
        else None


def _apply_serving_recipe(bundle: Bundle, files_dir: Path, *,
                          entry: Optional[CatalogEntry],
                          existing: Optional[Bundle], hooks, storage) -> None:
    """Template repair + engine flags, recorded on the bundle.

    A failed repair that finds a template an EARLIER run repaired keeps it:
    a network blip on a re-run must not silently turn tool calling off.
    """
    from .ingest import (repair_chat_template, serving_engine_args,
                         template_supports_tools)

    block = bundle.prompting
    hints = []
    if entry is not None and entry.base_model:
        hints = ([entry.base_model] if isinstance(entry.base_model, str)
                 else [b for b in entry.base_model if isinstance(b, str)])
    report = repair_chat_template(block, dest_dir=files_dir,
                                  source_repo=_source_repo(bundle, entry),
                                  base_hints=hints, hooks=hooks,
                                  storage=storage)
    if report.get("status") == "failed" and existing is not None:
        prev = ((existing.prompting or {}).get("chat_template") or {})
        prev_path = files_dir / str(prev.get("file") or "")
        if prev.get("file") and prev_path.is_file() and not prev_path.is_symlink():
            block["chat_template"] = {**prev, "repair": {
                "status": "kept-previous", "reasons": report.get("reasons")}}
            block.setdefault("constraints", {})["supports_tools"] = \
                template_supports_tools(prev_path.read_text(encoding="utf-8"))

    tpl = block.get("chat_template") or {}
    if tpl.get("file") and (files_dir / tpl["file"]).is_file():
        size = (files_dir / tpl["file"]).stat().st_size
        bundle.files = [f for f in bundle.files if f.name != tpl["file"]]
        bundle.files.append(BundleFile(name=tpl["file"], role="template",
                                       size_bytes=size))
        if tpl.get("url"):
            bundle.source["chat_template_source"] = tpl["url"]
    bundle.engine_args = {**(bundle.engine_args or {}),
                          **serving_engine_args(block, engine=bundle.engine,
                                                files_dir=files_dir,
                                                hooks=hooks)}


def _bundle_from_entry(entry: CatalogEntry, variant: CatalogFormat,
                       bundle_id: str, path: Path,
                       files: list[BundleFile]) -> Bundle:
    """The manifest skeleton a catalog entry implies (pre-ingest)."""
    return Bundle(
        id=bundle_id,
        capability=capability_for(entry.modality, getattr(entry, "task", None)),
        path=path,
        display_name=entry.display_name,
        engine=variant.engine,
        format=variant.format,
        quant=variant.quant,
        parameters=(f"{variant.param_b:g}B" if variant.param_b else None),
        files=files,
        source={**entry.provenance, "catalog_id": entry.catalog_id, "source": entry.source},
        license=entry.license or None,
    )


def bundle_for_store_path(entry: CatalogEntry, variant: CatalogFormat,
                          link: dict[str, Path], *, storage=None,
                          root: Optional[Path] = None,
                          source_extra: Optional[dict] = None,
                          hooks=None, queue: bool = True) -> Bundle:
    """Materialize the bundle for model files already in a store.

    The id is :func:`bundle_id_for` with the quant read off the weights file
    when the catalog variant names none, so two quants of one repo pulled into
    one store directory become two bundles, and a later ``adopt`` of the same
    file lands on the same id as the pull that wrote it.
    """
    from dataclasses import replace

    weights = sorted(n for n in link if _role_for(n) == "weights")
    quant = variant.quant or next(
        (q for q in (_quant_of(Path(n).name) for n in weights) if q), None)
    v = replace(variant, quant=quant)
    bid = bundle_id_for(entry, v)        # the id rule stays: a re-pull lands on the same id
    facts = files_facts(variant, weights)
    bundle = _bundle_from_entry(entry, facts, bid, Path(bid), [])
    if facts.quant and facts.quant.lower() not in (bundle.display_name or "").lower():
        bundle.display_name = f"{bundle.display_name or bid} ({facts.quant})"
    if source_extra:
        bundle.source.update(source_extra)
    return materialize_bundle(bundle, link=link, entry=entry, storage=storage,
                              root=root, hooks=hooks, queue=queue)


#: A weights file's format, by its extension.
_FORMAT_OF_EXT = {".gguf": "gguf", ".safetensors": "safetensors", ".sft": "safetensors",
                  ".onnx": "onnx", ".ckpt": "ckpt", ".pt": "pt", ".pth": "pt", ".bin": "bin"}


def files_facts(variant: CatalogFormat, weights: list[str]) -> CatalogFormat:
    """The variant as the files it brought say it is. The catalog DECLARES a
    format (a picture model is "safetensors fp16" whatever its repo ships);
    the downloaded weights are the evidence. MEASURED 2026-10-25: MODNet's
    six ONNX files were recorded as format safetensors, quant F16 (read off
    one of them, model_fp16.onnx). One format shared by every weights file
    replaces a declared other one (its declared precision goes with it); a
    quant stands only when every weights file names the same one."""
    from dataclasses import replace

    if not weights:
        return variant
    fmts = {_FORMAT_OF_EXT.get(Path(n).suffix.lower()) for n in weights}
    quants = {_quant_of(Path(n).name) for n in weights}
    out = variant
    if len(fmts) == 1 and None not in fmts and fmts != {variant.format}:
        out = replace(out, format=next(iter(fmts)), precision=None)
    if not variant.quant and len(quants) == 1 and None not in quants:
        out = replace(out, quant=next(iter(quants)))
    return out


def _pair_projector_into(link: dict[str, Path], weights: list[str]) -> Optional[dict]:
    """Keep exactly one vision projector in ``link``: the one that fits.

    A unit may carry several ``mmproj`` files (a vision dir holds a Q8_0 and an
    F16) or none (a flat bucket file); either way the pair is decided by the
    GGUF headers (:func:`okuro.ai_models.projector.pair_projector`), first
    among the unit's own projectors, then across the model's store. Every
    other projector is dropped from ``link``. Returns the pairing, or None.
    """
    first = link.get(weights[0]) if weights else None
    if first is None or Path(first).suffix.lower() != ".gguf":
        return None
    from .projector import pair_projector

    own = [n for n in link if _role_for(n) == "projector"]
    pair = pair_projector(Path(first), pool=[Path(link[n]) for n in own]) if own else None
    if pair is None:
        pair = pair_projector(Path(first))
    for n in own:
        link.pop(n, None)
    if pair is None:
        return None
    link[Path(pair["path"]).name] = Path(pair["path"])
    return pair


# ---------------------------------------------------------------------------
# P6 — the store-aware pull
#
# Everything above this line writes into okuro's OWN bundle store
# (``~/.okuro/models/bundles``), which is where a model okuro itself serves
# belongs. Everything below writes into a DECLARED MODEL STORE — the hot NVMe
# or cold archive this host actually keeps its models on — and registers the
# result as a unit so `model_inventory` can see it.
#
# The two coexist rather than one replacing the other: a bundle is okuro's
# serving format and `inference/engine.py` reads it, while a store unit is what
# every OTHER tool on the box reads. A host that declares no store keeps the
# bundle behaviour it has today, unchanged.
# ---------------------------------------------------------------------------

import fnmatch
import logging
import os
from dataclasses import asdict

log = logging.getLogger("okuro.ai_models.acquire")

HEADROOM_CONVENTION_KEY = "ai_models.headroom_warn_gb"
RESULTS_URLS_CONVENTION_KEY = "ai_models.results_urls"

#: Below this much free space AFTER the pull, every surface says so — and the
#: pull proceeds anyway. Ruling 8, 2026-09-15: there is NO headroom floor and a
#: download is never refused for space. Overridable per host.
DEFAULT_HEADROOM_WARN_GB = 50.0

#: modality -> the store bucket a model of that kind is filed under. This is
#: the INVERSE of ``fitting.modality_dirs``, which reads a bucket name back
#: into a modality; the two must agree or a model lands somewhere the scanner
#: then re-reads as a different kind of thing.
#:
#: Only generic category words, the rule P1 set for store paths and P3 for GPU
#: names: a host's own project buckets are host data and live in config.
_MODALITY_BUCKET = {
    "text": "text",
    "embedding": "text",
    "image": "image",
    "video": "video",
    "audio": "audio",
    "vision": "vision",
    "3d": "3d",
}

#: Shipped ``results_urls``. One entry, and it is okuro's OWN route — relative,
#: so it is correct on every host and names nothing host-specific. Loopback
#: ports belong to the host, not to the repo, and go in config beside
#: ``model_stores``.
_DEFAULT_RESULTS_URLS = {
    "image": "/studio",
    "video": "/studio",
}


def bucket_for(modality: Optional[str], fmt: Optional[str] = None) -> str:
    """The store subdirectory a model of this modality and format belongs in.

    GGUF gets its own subdir under the modality bucket because that is how a
    store that holds both a GGUF and a HuggingFace checkout of the same family
    keeps them apart, and because the loose-weights bucket rule in P1's scanner
    is what turns ``text/gguf/`` into one unit per file.
    """
    base = _MODALITY_BUCKET.get((modality or "").lower())
    if base is None:
        # W8: no default bucket. A model of unknown kind filed under `text`
        # was invisible to the runtime that would run it.
        raise AcquisitionError(
            f"no store bucket for modality {modality or '(unknown)'} — name where "
            f"it goes (`to`: a folder the runtime reads)")
    return f"{base}/gguf" if (fmt or "").lower() == "gguf" else base


@dataclass
class Destination:
    """Where a pull will put a model, and which store owns that path."""

    store: str
    store_path: Path
    tier: str
    bucket: str
    leaf: str
    rel_path: str
    path: Path
    why: str = ""

    def to_dict(self) -> dict:
        return {"store": self.store, "store_path": str(self.store_path),
                "tier": self.tier, "bucket": self.bucket, "leaf": self.leaf,
                "rel_path": self.rel_path, "path": str(self.path),
                "why": self.why}


def _leaf_of(ref: str) -> str:
    """The directory name a reference becomes on disk.

    Sanitised, because a Civitai model name can carry anything a person typed
    into a web form, including path separators and non-ASCII scripts.
    """
    raw = str(ref or "").strip().strip("/")
    if ":" in raw and "/" not in raw.split(":", 1)[0]:
        raw = raw.split(":", 1)[1]          # huggingface:Org/Name -> Org/Name
    leaf = raw.split("/")[-1].strip() or "model"
    leaf = re.sub(r"[^A-Za-z0-9._+-]+", "-", leaf).strip("-._")
    return leaf or "model"


def _inside(root: Path, candidate: Path) -> bool:
    """True when ``candidate`` is ``root`` or lies under it, textually.

    Textual on purpose: ``os.path.realpath`` would follow a symlink out of the
    store and then judge the TARGET, and a store whose bucket is a link to
    another disk is a normal thing. The question this answers is whether the
    path okuro is about to create is addressed inside a declared store.
    """
    r = os.path.normpath(str(root))
    c = os.path.normpath(str(candidate))
    return c == r or c.startswith(r.rstrip("/") + os.sep)


def pick_store(store: Optional[str] = None):
    """The store a pull lands in — ``(ModelStore, why)`` or ``(None, reason)``.

    THE RULE lives in :func:`okuro.ai_models.model_store.resolve` (M3) and is
    the same one ``swap._predicted_destination`` states for an undownloaded
    release: an explicitly named store wins, then the store the owner chose
    for new models, then the first HOT store, then the first declared store.
    Never the cold archive by default — pointing a hot consumer at the archive
    is the one thing the storage policy forbids outright; the owner may choose
    it. An observe store (read-only) is never a destination, named or default
    (critique L5).
    """
    from .model_store import resolve

    return resolve(store)


def destination_for(ref: str, *, modality: Optional[str] = None,
                    fmt: Optional[str] = None, store: Optional[str] = None,
                    to: Optional[str] = None, bucket: Optional[str] = None,
                    name_hint: Optional[str] = None
                    ) -> tuple[Optional[Destination], str]:
    """Where a model goes — ``(Destination, why)`` or ``(None, reason)``.

    ONE function, and it is the only one. ``swap._predicted_destination``
    calls it with the bucket of the unit being replaced, a pull calls it with
    the release's modality; both get the same store, the same containment
    check and the same shape of answer, because a predicted destination that
    did not match the real one would make every swap diff a lie.

    ``to`` is a path RELATIVE to the store root and overrides the bucket rule.
    A path that would land outside the chosen store is refused — the one hard
    refusal in this phase, and it is about writing outside a declared store,
    not about space.
    """
    chosen, why = pick_store(store)
    if chosen is None:
        return None, why

    leaf = _leaf_of(ref)
    # A Civitai reference is an opaque NUMBER, and a directory called 133005
    # tells a person nothing. Where the source publishes a name, the id is
    # kept as a suffix so the directory stays unique and traceable.
    if leaf.isdigit() and name_hint:
        leaf = f"{_leaf_of(name_hint)}-{leaf}"
    if to:
        rel = os.path.normpath(os.path.expanduser(str(to).strip()))
        if os.path.isabs(rel):
            # an absolute `to` (a runtime search dir, W8) names a place in
            # THIS store; anywhere else is refused below by the containment
            if not _inside(chosen.path, Path(rel)):
                return None, (f"{to} is outside the {chosen.name} store "
                              f"({chosen.path}) — a pull never writes outside the "
                              f"store new models land in")
            rel = os.path.relpath(rel, str(chosen.path))
        rel = rel.strip("/")
        buck = os.path.dirname(rel)
        leaf = os.path.basename(rel) or leaf
        why = f"{why}; path given with --to"
    else:
        try:
            buck = (bucket if bucket is not None
                    else bucket_for(modality, fmt)).strip("/")
        except AcquisitionError as exc:
            return None, str(exc)
        rel = f"{buck}/{leaf}" if buck else leaf
        why = (f"{why}; bucket {buck or '(store root)'} from "
               + ("the unit being replaced" if bucket is not None
                  else f"modality {modality}"
                       + (f" + format {fmt}" if fmt else "")))

    path = Path(os.path.normpath(os.path.join(str(chosen.path), rel)))
    if not _inside(chosen.path, path):
        return None, (f"{path} is outside the {chosen.name} store "
                      f"({chosen.path}) — a pull never writes outside a "
                      f"declared store")
    return Destination(store=chosen.name, store_path=chosen.path,
                       tier=chosen.tier, bucket=buck, leaf=leaf,
                       rel_path=rel, path=path, why=why), why


def place(ref: str, *, modality: Optional[str] = None, task: Optional[str] = None,
          fmt: Optional[str] = None, store: Optional[str] = None,
          to: Optional[str] = None, file: Optional[str] = None,
          kind: Optional[str] = None, name_hint: Optional[str] = None,
          dirs=None) -> tuple[Optional[Destination], str]:
    """Where a PULL lands — :func:`destination_for` plus the runtime rule (W8).

    A model a graph runtime runs (picture / video / 3D), or one whose kind is
    unknown, lands in a folder that runtime READS (``placement.search_dirs``)
    inside the store new models land in:

    * ``to`` given — taken as it is (relative to the store, or absolute in
      it) and refused unless it is at or under a search dir of ``kind``
      (any kind when none is known);
    * else the modality bucket when that is already such a folder;
    * else the first search dir of the file's kind in the store
      (``<dir>/<repo>``) — the kind is ``kind`` or read off the file's path
      (``vae/``, ``loras/``, ``clip_l``…);
    * else refused, naming what is missing. Never a default bucket: an
      unknown modality is not filed under ``text``.

    A model okuro serves through its bundle (text, vision-language, speech)
    keeps the bucket rule: its bundle links the files from wherever they are.
    """
    from . import placement as P

    cap = capability_for(modality, task) if modality else None
    unknown = (modality or "unknown").lower() == "unknown"
    if not unknown and cap not in P.GRAPH_CAPABILITIES:
        return destination_for(ref, modality=modality, fmt=fmt, store=store, to=to,
                               name_hint=name_hint)
    dirs = P.search_dirs() if dirs is None else dirs
    need = kind or (P.kind_of(file, {d.folder for d in dirs}) if file else None)
    what = f"a {need} file" if need else ("this model" if not unknown
                                          else "a model of unknown kind")
    if to:
        dest, why = destination_for(ref, store=store, to=to, name_hint=name_hint)
        if dest is None:
            return None, why
        no = P.refuse_to(dest.path, need, dirs) or (
            None if P.writable(dest.path) else f"{dest.path} is not writable for okuro")
        if no:
            return None, f"`to` refused for {what}: {no}"
        sd = P.search_dir_of(dest.path, need, dirs)
        dest.why = f"{why}; a {sd.folder} folder of the runtime ({sd.section})"
        return dest, dest.why
    if not unknown:
        dest, why = destination_for(ref, modality=modality, fmt=fmt, store=store,
                                    name_hint=name_hint)
        if (dest is not None and P.search_dir_of(dest.path, need, dirs) is not None
                and P.writable(dest.path)):
            sd = P.search_dir_of(dest.path, need, dirs)
            dest.why = f"{why}; read by the runtime as {sd.folder} ({sd.section})"
            return dest, dest.why
    chosen, why = pick_store(store)
    if chosen is None:
        return None, why
    if need is None:
        return None, (f"cannot place {what}: "
                      + ("its modality is unknown" if unknown else
                         f"the {modality} bucket is not a folder the runtime reads")
                      + " and its file names no model folder — name `kind` (CLI "
                      "--kind: a ComfyUI model folder, e.g. diffusion_models) or `to` "
                      "(CLI --to: a folder the runtime reads)")
    read = P.dirs_for(need, dirs, inside=chosen.path)
    cands = [d for d in read if P.writable(d.path)]
    if not cands:
        locked = (f" ({len(read)} it reads there are not writable for okuro: "
                  f"{', '.join(d.path for d in read[:3])})" if read else "")
        return None, (f"cannot place {what}: the runtime reads no writable {need} folder "
                      f"in the {chosen.name} store ({chosen.path}){locked}. "
                      + (P.refuse_to(str(chosen.path), need, dirs) or ""))
    sd = cands[0]
    rel = os.path.join(os.path.relpath(sd.path, str(chosen.path)), _leaf_of(ref))
    dest, why2 = destination_for(ref, store=chosen.name, to=rel, name_hint=name_hint)
    if dest is None:
        return None, why2
    dest.why = f"{why}; the runtime's {need} folder ({sd.section}: {sd.path})"
    return dest, dest.why


# --- headroom: a warning with numbers, never a refusal (ruling 8) -----------


def headroom_warn_gb() -> float:
    """How little free space after a pull is worth saying out loud."""
    try:
        from okuro.yu.conventions import get_convention

        raw = get_convention(HEADROOM_CONVENTION_KEY, DEFAULT_HEADROOM_WARN_GB)
        return float(raw)
    except Exception:          # a bad convention must never block a download
        return DEFAULT_HEADROOM_WARN_GB


@dataclass
class Headroom:
    """Free space on the destination store against what the pull will add."""

    store: str
    free_gb: Optional[float]
    total_gb: Optional[float]
    size_gb: Optional[float]
    after_gb: Optional[float]
    margin_gb: float
    warn: bool
    size_known: bool
    text: str
    #: False when the download is BIGGER than the free space — it cannot
    #: finish, so it is refused before any byte moves (flow 4, B8). Not a
    #: headroom floor: a pull that merely leaves little room still runs.
    fits: Optional[bool] = None
    #: The user's sentence when it does not fit: "Needs 30 GB, you have 12."
    short: Optional[str] = None

    def to_dict(self) -> dict:
        return asdict(self)


def headroom_for(dest: Destination, size_gb: Optional[float],
                 free_gb: Optional[float] = None,
                 total_gb: Optional[float] = None) -> Headroom:
    """The headroom line every surface prints — and it NEVER refuses.

    Ruling 8, 2026-09-15: there is no headroom floor. A pull that would fill
    the disk is still a pull; what okuro owes the person is the numbers, on
    every surface, before the bytes move.

    ``free_gb`` is injectable so the warning can be tested and demonstrated
    without filling a real disk. Left out, it is measured live through the
    same ``ModelStore.free()`` the inventory store bar reads, so a warning and
    a bar can never disagree about one disk.
    """
    from .store_scan import resolve_store

    if free_gb is None or total_gb is None:
        store = resolve_store(dest.store)
        measured = store.free() if store else (None, None)
        free_gb = free_gb if free_gb is not None else measured[0]
        total_gb = total_gb if total_gb is not None else measured[1]

    margin = headroom_warn_gb()
    known = size_gb is not None and size_gb > 0
    after = (round(free_gb - size_gb, 1)
             if known and free_gb is not None else None)
    warn = after is not None and after < margin

    if free_gb is None:
        text = (f"headroom unknown — free space on the {dest.store} store "
                f"could not be read")
    elif not known:
        text = (f"size unknown — the source publishes no size for this "
                f"model, so the {free_gb:.1f} GB free on {dest.store} cannot "
                f"be checked against it. Proceeding.")
    elif warn:
        text = (f"HEADROOM WARNING — {dest.store} has {free_gb:.1f} GB free, "
                f"this pull adds {size_gb:.1f} GB, leaving {after:.1f} GB "
                f"against a {margin:.0f} GB margin. Downloading anyway: there "
                f"is no headroom floor.")
    else:
        text = (f"headroom ok — {dest.store} has {free_gb:.1f} GB free, this "
                f"pull adds {size_gb:.1f} GB, leaving {after:.1f} GB "
                f"(margin {margin:.0f} GB).")
    from .space import disk_fit

    fit = disk_fit(size_gb if known else None, free_gb)
    return Headroom(store=dest.store, free_gb=free_gb, total_gb=total_gb,
                    size_gb=round(size_gb, 2) if known else None,
                    after_gb=after, margin_gb=margin, warn=warn,
                    size_known=bool(known), text=text,
                    fits=fit["fits"], short=fit["text"])


# --- where to see the results ----------------------------------------------


def results_urls() -> dict:
    """``{consumer_or_modality: url}`` for this host.

    The shipped default carries okuro's own relative route and nothing else.
    A host's loopback ports are host data — they belong beside ``model_stores``
    in ``~/.okuro/config.yaml``, not in this repo, which is the rule P1 set for
    store paths and P3 for GPU names.
    """
    out = dict(_DEFAULT_RESULTS_URLS)
    try:
        from okuro.yu.conventions import get_convention

        extra = get_convention(RESULTS_URLS_CONVENTION_KEY, {}) or {}
        if isinstance(extra, dict):
            out.update({str(k).lower(): str(v) for k, v in extra.items()})
        else:
            log.warning("%s must be a mapping of {name: url}",
                        RESULTS_URLS_CONVENTION_KEY)
    except Exception:
        pass
    return out


def results_for(modality: Optional[str] = None,
                consumers: Optional[Iterable[str]] = None) -> list[dict]:
    """Where a person goes to SEE what this model produces.

    A declared CONSUMER wins over the modality: the tool that actually loads
    this model is a better answer than the kind of model it is. Nothing
    declared is an empty list, not a guess.
    """
    table = results_urls()
    seen: set[str] = set()
    out: list[dict] = []
    for name in list(consumers or []):
        url = table.get(str(name).lower())
        if url and url not in seen:
            seen.add(url)
            out.append({"label": str(name), "url": url, "via": "consumer"})
    if modality:
        url = table.get(str(modality).lower())
        if url and url not in seen:
            seen.add(url)
            out.append({"label": str(modality), "url": url, "via": "modality"})
    return out


# --- what a pull would actually fetch ---------------------------------------


@dataclass
class ResolvedFiles:
    """The file list a pull would fetch, and how it was narrowed."""

    source: str
    files: list[dict]                     # [{name: file reference, size_bytes|None}]
    patterns: list[str]                   # globs over references (the download's filter)
    total_bytes: Optional[int]
    sizes_known: bool
    why: str
    #: W7: what okuro's completeness priors find missing in this file set —
    #: said to the owner, never a refusal
    warnings: list = field(default_factory=list)
    #: the listed files the download fetches (``sources.ListedFile``)
    picked: list = field(default_factory=list)

    @property
    def total_gb(self) -> Optional[float]:
        return (round(self.total_bytes / (1024 ** 3), 2)
                if self.total_bytes else None)

    def to_dict(self) -> dict:
        return {"source": self.source, "files": self.files,
                "patterns": self.patterns, "total_bytes": self.total_bytes,
                "total_gb": self.total_gb, "sizes_known": self.sizes_known,
                "why": self.why, "warnings": list(self.warnings)}


def _hf_repo_files(repo_id: str, revision: str, token) -> list[dict]:
    """``[{name, size_bytes}]`` for a HuggingFace repo, sizes where published.

    ``model_info(files_metadata=True)`` is the only listing that carries a
    size, and the size is what the headroom line needs — the catalog's
    ``size_gb`` is a card figure that may be absent or an estimate, while this
    is the byte count of the files this pull will actually request.
    """
    from huggingface_hub import HfApi

    from .source_http import hf_errors, hf_identity

    # typed where raised: 401 sign in / 403 refused / 404 gone are permanent
    with hf_errors():
        info = HfApi(**hf_identity("model-source")).model_info(
            repo_id, revision=revision, files_metadata=True, token=token)
    out: list[dict] = []
    for sib in (getattr(info, "siblings", None) or []):
        name = getattr(sib, "rfilename", None)
        if not name:
            continue
        # the LFS sha256 is the digest Hugging Face publishes for the file —
        # what the pull verifies the landed bytes against
        lfs = getattr(sib, "lfs", None) or {}
        sha = (lfs.get("sha256") if isinstance(lfs, dict) else getattr(lfs, "sha256", None))
        out.append({"name": name, "size_bytes": getattr(sib, "size", None),
                    "sha256": sha or None})
    return out


def resolve_files(entry: CatalogEntry, variant: CatalogFormat, *,
                  file: Optional[str] = None, storage=None,
                  lister: Optional[Callable[[], list[dict]]] = None,
                  record_fetcher: Optional[Callable[[], object]] = None
                  ) -> ResolvedFiles:
    """Decide WHICH files a pull fetches, before fetching any of them.

    Every source the same way (``ai_models.sources``): the source's adapter
    lists the release — its live record read by the SAME parser the stored
    manifest was written with, so the listing names each file by the
    reference Try, the consent and the size check carry — and a named
    ``file`` is read by THE matcher, ``sources.select``, the one the size
    check (``jobs.pull.named_file_gb``) calls. No ``file``: the adapter's
    default pick for the entry's variant.

    ``file`` is a file reference: exactly as listed, a glob (``*Q4_K_M*``:
    one quant of a 27-file GGUF repo, not every quant), or — for a source
    whose files land by their leaf name — that leaf when it is unique. A
    reference that names nothing listed raises ``FileRefError`` (permanent).

    ``lister`` (rows ``{name, size_bytes}`` already in reference form) /
    ``record_fetcher`` (the source's raw record) are injection points, not
    decoration: the dry-run must be provable to make no download, and a test
    that injects the listing proves the whole path with no network at all.
    """
    from . import sources as S

    src = S.adapter(entry.source)
    if src is None:
        raise AcquisitionError(f"Unsupported source: {entry.source}",
                               error_class="permanent", error_cause="not_acquirable")
    if lister is not None:
        listing = [S._as_listed(r, src) for r in lister()]
    else:
        listing = src.listing(entry, storage=storage, fetch=record_fetcher)
    warnings: list[str] = []
    if file:
        picked = S.select(listing, file, src.name)
        patterns = [S.escape(f.ref) for f in picked]
        why = f"named with --file ({file})"
    else:
        patterns, why, warnings = src.default_pick(entry, variant, listing)
        picked = [f for f in listing if S.matches(f.ref, patterns)]
        if not picked:
            raise AcquisitionError(
                f"{entry.catalog_id}: no file matches {patterns} — the source lists "
                f"{len(listing)} file(s)")
        # a whole-release pull is ONE model: say what the priors miss in it. A
        # single file is one part of a file-by-file onboarding; the consent
        # question reads the plan's whole file set (file_set_gaps).
        from .completeness import file_set_gaps

        warnings += [w for w in file_set_gaps(
            [f.ref for f in picked],
            capability_for(entry.modality, getattr(entry, "task", None))
            if entry.modality not in (None, "unknown") else None) if w not in warnings]
    sizes = [f.size for f in picked]
    known = bool(sizes) and all(s is not None for s in sizes)
    return ResolvedFiles(source=src.name,
                         files=[{"name": f.ref, "size_bytes": f.size} for f in picked],
                         patterns=patterns,
                         total_bytes=(sum(s for s in sizes if s) if known else None),
                         sizes_known=known, why=why, warnings=warnings, picked=picked)


# --- registration: a downloaded model is not installed until okuro can see it


def units_under(store: str, rel_path: str) -> list[dict]:
    """The unit rows at or below one store-relative path, enriched.

    Enriched the same way the inventory page enriches them — consumers, tier
    and the placement space — because "the unit is registered" has to mean the
    same thing on the pull result as on the Inventory tab.
    """
    from .store_scan import (_COLS, _attach_consumers, _attach_fits,
                             _attach_results, _shape)

    from okuro.db import get_db

    rel = str(rel_path or "").strip("/")
    rows = get_db().fetchall(
        f"SELECT {', '.join(_COLS)} FROM model_units "
        f"WHERE store = ? AND (rel_path = ? OR rel_path LIKE ?) "
        f"ORDER BY size_bytes DESC",
        (store, rel, rel + "/%"))
    units = [_shape(dict(r)) for r in rows]
    _attach_consumers(units)
    _attach_fits(units)
    _attach_results(units)
    return units


def register_unit(dest: Destination) -> dict:
    """Scoped scan -> lineage -> fit, for the ONE path a pull just wrote.

    The order is the one ``store_scan.scan_task`` already settled and for the
    same reasons: lineage parses a name and needs the unit row to exist, fit
    reads the lineage columns for params and quant and needs the parse. Run
    the other way round, a freshly pulled model is placed as if its size and
    quant were unknown.

    Scoped, not store-wide: a whole-store walk after a 2 GB download re-stats
    a terabyte to learn one thing, and its MISSING sweep would speak about
    paths this call never looked at.
    """
    from .fitting import detect_hardware, fit, persist_fits, subject_from_unit
    from .lineage import persist_unit_lineage
    from .store_scan import resolve_store, sync_path

    store = resolve_store(dest.store)
    if store is None:
        return {"ok": False, "units": [],
                "reason": f"store {dest.store} is no longer declared"}

    scan = sync_path(store, dest.rel_path)
    units = units_under(dest.store, dest.rel_path)
    if not units:
        return {"ok": False, "scan": scan, "units": [],
                "reason": (f"the scan found no model unit under "
                           f"{dest.rel_path} — the download produced files "
                           f"the unit rules do not read as a model")}

    lineage = persist_unit_lineage([dict(u) for u in units])

    # Soft code-safety scan (never blocks a pull): flag pickle formats, scan
    # them with picklescan, quarantine a dangerous import. The verdict rides on
    # model_units.safety for the Try card; the owner decides. See ai_models.safety.
    from .safety import persist_unit_safety
    try:
        safety = persist_unit_safety([dict(u) for u in units])
    except Exception as exc:          # a scan never fails a pull
        log.debug("safety scan step failed: %s", exc)
        safety = {"scanned": 0, "error": str(exc)}

    hw = detect_hardware(now=False)
    fitted = 0
    for row in units_under(dest.store, dest.rel_path):
        try:
            persist_fits("unit", row["unit_id"], fit(subject_from_unit(row), hw))
            fitted += 1
        except Exception as exc:          # one bad unit never fails a pull
            log.debug("fit failed for %s: %s", row.get("unit_id"), exc)

    fresh = units_under(dest.store, dest.rel_path)
    return {"ok": True, "scan": scan, "lineage": lineage, "fits": fitted,
            "safety": safety,
            "units": fresh, "unit_ids": [u["unit_id"] for u in fresh]}


# --- the one call every P6 surface renders ----------------------------------


def _refused(result: dict, exc: AcquisitionError) -> dict:
    """``result`` ended by ``exc``: its words as the reason and, when it was
    typed where raised, its class and cause (``okuro.jobs.failure``)."""
    result["reason"] = str(exc)
    if exc.error_class:
        result.update(error_class=exc.error_class, error_cause=exc.error_cause,
                      error_reason=str(exc))
    return result


#: HTTP statuses that mean the source answered "this model is not here" (a
#: missing or private repo answers 401 to an anonymous HF lookup)
_NOT_THERE = (400, 401, 403, 404, 410)


def pull_model(ref: str, *, store: Optional[str] = None,
               to: Optional[str] = None, file: Optional[str] = None,
               dry_run: bool = False, storage=None,
               progress_cb: Optional[Callable[[dict], None]] = None,
               free_gb: Optional[float] = None,
               size_gb: Optional[float] = None,
               entry: Optional[CatalogEntry] = None,
               lister: Optional[Callable[[], list[dict]]] = None,
               record_fetcher: Optional[Callable[[], object]] = None,
               bundle_root: Optional[Path] = None,
               recipe_hooks=None, modes: Optional[Iterable[str]] = None,
               byte_cap=None, kind: Optional[str] = None,
               request_id: Optional[str] = None, make_bundle: bool = True) -> dict:
    """Pull ``ref`` into a declared model store and register the result.

    ``ref`` is a model reference in the ONE grammar (``ai_models.refs``) — a
    bare HuggingFace repo id, ``huggingface:Org/Name``, ``civitai:<id>``, or any
    of them with ``:<file>``; ``file`` names the same file or none. A reference
    that cannot be read, or that the source answers "not here", ends
    ``error_class: permanent, error_cause: invalid_args`` (no retry can
    change it); no answer from the source stays transient. Every error typed
    where it is raised (``AcquisitionError.error_class`` — a file the source
    does not list, a variant it cannot download) is carried into the result
    the same way, so the job's verdict never has to be read from its text.

    Order: resolve -> destination -> files -> headroom (WARN, never refuse)
    -> download -> scoped scan -> lineage -> fit -> mark the discovery
    installed -> materialize a bundle (text / image) whose files are SYMLINKS
    to the store unit, so what was downloaded is servable by the engine and
    the Studio. ``dry_run`` stops after headroom and is the only mode that
    reaches no ``_download_to`` call at all.

    ``free_gb`` and ``size_gb`` are injection points for the headroom
    demonstration and its test: a warning about a disk that is not full has to
    be producible without filling a disk. ``recipe_hooks`` (an
    ``ingest.RecipeHooks``) injects the template fetch and the engine probe.

    ``byte_cap`` (``byte_cap.ByteCap``; owner decision O3 = C — a download
    under the owner's Try permission): a file list bigger than what is left
    of the cap stops before any byte; otherwise the bytes really written are
    counted and the transfer stops before passing the cap. Either way the
    result is ``ok: False, state: "over_cap"`` with ``over_cap = {written_bytes,
    cap_bytes, needed_bytes}`` (needed = written before this call + the
    listed size, None when the source publishes no size); partial files stay.

    ``kind`` (W8): the runtime model folder the file belongs in
    (``diffusion_models``, ``loras``…) when its path does not say; see
    :func:`place`. ``to`` is refused unless the runtime reads it.

    ``request_id`` (M2): the onboarding request this file is for. Every file
    pulled under one request materializes into ONE bundle, named for the
    request's model, whichever repo each file came from; a component that
    lands before the model's weights waits in that bundle's ``files/`` and
    joins when the weights land. ``make_bundle=False`` downloads and registers
    only (a caller that assembles the bundle itself).
    """
    from .refs import CAUSE, InvalidModelRef, parse_model_ref

    result: dict = {"ok": False, "ref": ref, "dry_run": bool(dry_run)}

    # ONE grammar (ai_models.refs): "<source>:<repo>[:<file>]", a bare HF repo
    # id, or ref + file. The resolver is asked for the REPO; the file is
    # resolve_files' (live task-20261013-000603: "<repo>:<file>" was sent to
    # the HF API whole and failed 6x as "could not resolve").
    try:
        mref = parse_model_ref(ref, file)
    except InvalidModelRef as exc:
        result.update(reason=str(exc), error_class="permanent", error_cause=CAUSE)
        return result
    cid, file = mref.catalog_id, mref.file

    if entry is None:
        from .discovery import http_status, resolve_entry

        with http_status() as answered:
            entry = resolve_entry(cid, storage)
        if entry is None:
            code = answered.get("code")
            if code in _NOT_THERE:
                # The source answered: no such model (or not for this token).
                # The same reference fails the same way on every retry.
                result.update(
                    reason=(f"{cid} was not found at {mref.source} (HTTP {code}) — check the "
                            f"reference: the repo goes in the catalog id, one file of it in "
                            f"'file'"),
                    error_class="permanent", error_cause=CAUSE)
            else:
                result["reason"] = (f"could not look up {cid} at {mref.source} — "
                                    + (f"HTTP {code}" if code else "no answer")
                                    + "; it is tried again")
            return result
    if modes and (entry.modality or "unknown") == "unknown":
        # The catalog could not classify it (e.g. a Comfy-Org repack); the
        # onboarding request's researched modes name the bucket instead.
        from dataclasses import replace

        from .modes import modality_of

        hinted = modality_of(list(modes))
        if hinted:
            entry = replace(entry, modality=hinted)
    result["catalog_id"] = entry.catalog_id
    result["display_name"] = entry.display_name or entry.catalog_id
    result["modality"] = entry.modality

    try:
        acq = plan(entry, file=file)
    except AcquisitionError as exc:
        return _refused(result, exc)
    result["format"] = acq.variant.format
    result["quant"] = acq.variant.quant

    check_credentials(acq, storage)

    dest, why = place(cid, modality=entry.modality, task=getattr(entry, "task", None),
                      fmt=acq.variant.format, store=store, to=to, file=file,
                      kind=kind, name_hint=entry.display_name)
    if dest is None:
        # a placement refusal is the same on every retry: the args must change
        result.update(reason=why, error_class="permanent", error_cause="invalid_args")
        return result
    result["destination"] = dest.to_dict()

    try:
        resolved = resolve_files(entry, acq.variant, file=file, storage=storage,
                                 lister=lister, record_fetcher=record_fetcher)
    except AcquisitionError as exc:
        # e.g. a file the source does not list (typed permanent where it is
        # raised: sources.select) — live task-20261016-092045 6.1 ended in a
        # bare traceback the job then classed transient and retried 3x
        return _refused(result, exc)
    result["files"] = resolved.to_dict()
    # what a pull of these files lands, by name under the destination — the
    # pull job counts exactly these (jobs.pull._landed_bytes)
    result["landed_names"] = [p.local or p.ref for p in resolved.picked]
    # W7: completeness priors inform (dry run, consent), never refuse
    result["warnings"] = list(resolved.warnings)

    size = (size_gb if size_gb is not None
            else resolved.total_gb
            if resolved.total_gb else (acq.variant.size_gb or None))
    head = headroom_for(dest, size, free_gb=free_gb)
    result["headroom"] = head.to_dict()
    # Logged only for a real pull. A dry run RETURNS the line to whoever asked
    # for it, and logging it as well prints it twice on the command line.
    if head.warn and not dry_run:
        log.warning("%s", head.text)

    if dry_run:
        result["ok"] = True
        result["state"] = "dry-run"
        result["results"] = results_for(entry.modality)
        return result

    # A download bigger than the free space cannot finish: say so before any
    # byte moves ("Needs 30 GB, you have 12."), instead of failing half-way.
    if head.fits is False:
        result["reason"] = head.short
        result["state"] = "does-not-fit"
        return result

    def _over_cap(written: int, passed: bool) -> dict:
        listed = resolved.total_bytes if resolved.sizes_known else None
        result.update(ok=False, state="over_cap", over_cap={
            "written_bytes": int(written), "cap_bytes": byte_cap.cap_bytes,
            "needed_bytes": (int(written_before + listed) if listed else None),
            "passed": passed})
        result["reason"] = ("Download bigger than you allowed: stopped at "
                            f"{gb_text(written)} of {gb_text(byte_cap.cap_bytes)} "
                            "— the partial file is kept")
        return result

    written_before = byte_cap.written if byte_cap is not None else 0
    if byte_cap is not None and resolved.sizes_known and resolved.total_bytes \
            and resolved.total_bytes > byte_cap.remaining:
        return _over_cap(byte_cap.written, False)

    dest.path.mkdir(parents=True, exist_ok=True)
    stop = None
    if progress_cb is not None:
        import threading

        stop = threading.Event()
        total = resolved.total_bytes or 0

        def _poll() -> None:
            while not stop.is_set():
                try:
                    dl = sum(f.stat().st_size for f in dest.path.rglob("*")
                             if f.is_file())
                    progress_cb({"downloaded_bytes": dl, "total_bytes": total})
                except Exception:      # progress is best-effort, always
                    pass
                stop.wait(1.0)

        threading.Thread(target=_poll, name="store-pull-progress",
                         daemon=True).start()
    try:
        if byte_cap is None:
            files = _download_to(entry, acq.variant, dest.path, resolved, storage)
        else:
            from .byte_cap import ByteCapExceeded

            try:
                files = _download_to(entry, acq.variant, dest.path, resolved, storage,
                                     byte_cap=byte_cap)
            except ByteCapExceeded as exc:
                return _over_cap(exc.written_bytes, True)
    finally:
        if stop is not None:
            stop.set()

    # b6 (+ review N2): THIS pull's files are the ones its resolver picked from
    # the source's own listing (landed_names), whatever the patterns — a broad
    # default pattern also matches an earlier pull's files in a shared folder;
    # each by its name and where it landed under the destination
    files, paths = _this_pulls_files(files, result.get("landed_names") or [])
    result["downloaded"] = [{"name": f.name, "path": paths[i], "size_bytes": f.size_bytes}
                            for i, f in enumerate(files)]
    # a download size the owner reads: decimal GB (okuro.units)
    result["downloaded_gb"] = round(gb_of(sum(f.size_bytes for f in files)), 2)

    # every landed file against the digest its source publishes — before
    # anything registers or serves it (a mismatch never reaches a runtime)
    try:
        result["integrity"] = verify_landed(resolved.picked, dest.path, source=entry.source)
    except IntegrityError as exc:
        result.update(integrity=exc.rows, state="integrity_mismatch")
        return _refused(result, exc)

    # these files are okuro's download, whether a bundle follows or not (an
    # embedding model, a component alone): the record a model store move
    # carries them by (pull_records; a bundle's source.store_path alone left
    # every pull without a bundle behind)
    from .pull_records import record as _record_pull

    _record_pull(dest, paths, catalog_id=entry.catalog_id,
                 capability=capability_for(entry.modality, getattr(entry, "task", None)))

    reg = register_unit(dest)
    result["registration"] = reg
    result["units"] = reg.get("units") or []

    installed = False
    try:
        from .discoveries import mark_installed

        installed = bool(mark_installed(entry.catalog_id))
    except Exception as exc:
        log.debug("mark_installed failed for %s: %s", entry.catalog_id, exc)
    result["discovery_marked_installed"] = installed

    consumers: list[str] = []
    for u in result["units"]:
        consumers.extend([c.get("consumer") for c in (u.get("consumers") or [])
                          if c.get("consumer")])
    result["results"] = results_for(entry.modality, consumers)
    result["ok"] = bool(reg.get("ok"))
    result["state"] = "installed" if result["ok"] else "downloaded"

    # "Installed" used to stop at the store unit, which nothing in okuro can
    # SERVE: the engine and the Studio read bundles only. A registered model
    # of a servable modality gets its bundle here, linked, not copied.
    group = request_group(request_id)
    if group is not None and not group.get("bundle_id"):
        group = None              # the request names no modes: per reference
    cap = (group["capability"] if group else
           capability_for(entry.modality, getattr(entry, "task", None)))
    if result["ok"] and make_bundle and cap in BUNDLED_CAPABILITIES:
        result["bundle"] = _bundle_after_pull(entry, acq.variant, dest, files,
                                              storage, bundle_root, recipe_hooks,
                                              group=group)
    return result


def _bundle_summary(bundle: Bundle) -> dict:
    """What a pull / adopt result says about the bundle it wrote."""
    constraints = (bundle.prompting or {}).get("constraints", {}) or {}
    return {"ok": True, "id": bundle.id, "path": str(bundle.path),
            "capability": bundle.capability, "engine": bundle.engine,
            "engine_args": dict(bundle.engine_args or {}),
            "files": [{"name": f.name, "role": f.role} for f in bundle.files],
            "prompt_ready": bundle.prompting is not None,
            "supports_tools": constraints.get("supports_tools"),
            "context_length": bundle.context_length,
            # W7: what the completeness rules still miss — a warning, not a no
            "missing": list((bundle.source or {}).get("missing") or []),
            "activation": (bundle.qualification or {}).get("state")
            or ("activated" if (bundle.qualification or {}).get("activated") else None)}


def request_group(request_id: Optional[str], *, db=None) -> Optional[dict]:
    """The ONE bundle every file pulled for onboarding request ``request_id``
    goes into (M2): ``{request_id, catalog_id, display_name, capability,
    bundle_id}``, or None when there is no such request.

    Named for the REQUEST's model and capability (its researched modes), not
    for the repo a file came from: an onboarding pulls the denoiser from one
    repo and its encoders from another, and they are one model.
    """
    if not request_id:
        return None
    try:
        if db is None:
            from okuro.db import get_db

            db = get_db()
        row = db.fetchone("SELECT id, catalog_id, display_name, modes "
                          "FROM model_onboarding_requests WHERE id = ?", (request_id,))
    except Exception as exc:  # noqa: BLE001 — no request store: no group
        log.debug("onboarding request %s unreadable: %s", request_id, exc)
        return None
    if not row:
        return None
    row = dict(row)
    import json as _json

    try:
        modes = _json.loads(row.get("modes") or "[]") or []
    except ValueError:
        modes = []
    from .modes import modality_of

    modality = modality_of(modes) if modes else None
    cap = capability_for(modality) if modality else None
    name = row.get("display_name") or _leaf_of(row.get("catalog_id") or request_id)
    return {"request_id": row["id"], "catalog_id": row.get("catalog_id"),
            "display_name": name, "capability": cap,
            "bundle_id": f"{cap}.{_slug(name)}" if cap else None}


def _staged(files_dir: Path) -> dict[str, Path]:
    """Links a grouped pull left in a bundle's ``files/`` before the bundle
    had weights (no manifest yet): ``{name: target}``."""
    out: dict[str, Path] = {}
    if not files_dir.is_dir():
        return out
    for p in sorted(files_dir.rglob("*")):
        if p.is_symlink():
            out[str(p.relative_to(files_dir))] = Path(os.readlink(p))
    return out


def _bundle_after_pull(entry: CatalogEntry, variant: CatalogFormat,
                       dest: "Destination", files: list[BundleFile], storage,
                       root: Optional[Path], hooks=None,
                       group: Optional[dict] = None) -> dict:
    """Materialize the bundle the files this pull downloaded belong to.

    Without ``group``: the bundle of this reference, from exactly these files.
    With ``group`` (:func:`request_group`): the request's ONE bundle — this
    pull's files join the ones earlier pulls of the request linked.

    A bundle is written only once a weights file is among its files (M2): a
    component pulled alone (an encoder, a VAE, a LoRA) never becomes a bundle
    of its own. In a group it waits as a link in the bundle's ``files/`` and
    joins when the weights land. Completeness gaps are warnings (W7).

    Never raises: the download and the registration already succeeded, and a
    bundle problem is reported beside them rather than undoing them.
    """
    downloaded = {f.name for f in files}
    link = {rel: p for rel, p in unit_files(dest.path).items()
            if Path(rel).name in downloaded}
    if not link:
        return {"ok": False, "reason": "no downloaded file to make a bundle of"}
    extra = {"store": dest.store, "store_path": str(dest.path)}
    try:
        if group is None:
            bundle = bundle_for_store_path(entry, variant, link, storage=storage,
                                           root=root, source_extra=extra, hooks=hooks)
        else:
            from .bundle import load_bundle

            base = Path(root) if root is not None else bundles_root()
            target = base / group["bundle_id"]
            built = load_bundle(target) is not None
            if not built:
                link = {**_staged(target / "files"), **link}
            if not built and not any(_role_for(n) == "weights" for n in link):
                (target / "files").mkdir(parents=True, exist_ok=True)
                _link_files(target / "files", link)
                return {"ok": False, "staged": True, "id": group["bundle_id"],
                        "files": sorted(link),
                        "reason": (f"waits for the model's weights: {', '.join(sorted(link))} "
                                   f"joins bundle {group['bundle_id']} when they land")}
            main = next((n for n in link if _role_for(n) == "weights"), None)
            bundle = Bundle(
                id=group["bundle_id"], capability=group["capability"], path=target,
                display_name=group["display_name"],
                format=(Path(main).suffix.lstrip(".").lower() or None) if main else
                (load_bundle(target).format if built else None),
                source={"catalog_id": group["catalog_id"], "source": "onboarding",
                        "onboarding_request": group["request_id"], **extra})
            bundle = materialize_bundle(bundle, link=link, entry=None, storage=storage,
                                        root=base, hooks=hooks)
    except Exception as exc:          # noqa: BLE001 — reported, never raised
        log.warning("bundle not written for %s: %s", entry.catalog_id, exc)
        return {"ok": False, "reason": f"bundle not written: {exc}"}
    return _bundle_summary(bundle)


# --- adopt: a model already on disk becomes servable --------------------------


def _resolve_adopt_target(target: str) -> tuple[Optional[Path], Optional[str], Optional[str]]:
    """``(abs_path, store_name, rel_path)`` for a path or a ``store:rel`` unit id."""
    from .store_scan import configured_stores, resolve_store

    raw = str(target or "").strip()
    if ":" in raw and not raw.startswith(("/", "~", ".")):
        name, rel = raw.split(":", 1)
        store = resolve_store(name)
        if store is not None:
            return Path(store.path) / rel.strip("/"), store.name, rel.strip("/")
    path = Path(raw).expanduser().absolute()
    for store in configured_stores():
        if _inside(store.path, path):
            rel = os.path.relpath(str(path), str(store.path))
            return path, store.name, ("" if rel == "." else rel)
    return path, None, None


def _discovery_for(path: Path) -> Optional[dict]:
    """The discovery row a pull of this path would have come from, if any.

    The inverse of :func:`destination_for`: a pull lands in
    ``<bucket>/<_leaf_of(ref)>/``, so a row whose reference sanitises to the
    unit's directory (or file) name is the one. Installed rows win a tie.
    """
    try:
        from okuro.db import get_db

        rows = get_db().fetchall(
            "SELECT catalog_id, display_name, modality, status "
            "FROM model_discoveries")
    except Exception as exc:          # noqa: BLE001 — no store, no match
        log.debug("discovery lookup failed: %s", exc)
        return None
    names = ({_model_stem(path.name), path.parent.name} if path.is_file()
             else {path.name})
    hits = []
    for r in rows:
        r = dict(r)
        leaf = _leaf_of(r.get("catalog_id") or "")
        if leaf in names or any(n.endswith(f"-{leaf}") and leaf.isdigit()
                                for n in names):
            hits.append(r)
    hits.sort(key=lambda r: r.get("status") != "installed")
    return hits[0] if hits else None


def _model_stem(name: str) -> str:
    """A weights file name without its extension or shard suffix.

    Not ``Path.stem``: ``Qwen3.8-27B-Q4_K_M`` has no extension, and
    ``Path.stem`` would cut it at the version dot.
    """
    m = _SHARD_RE.match(name)
    if m:
        return m["stem"]
    low = name.lower()
    for suf in _WEIGHT_SUFFIXES:
        if low.endswith(suf):
            return name[: -len(suf)]
    return name


#: Weight file stems that name no model (diffusers / HF defaults).
_GENERIC_STEM = re.compile(r"^(model|diffusion_pytorch_model|pytorch_model|weights|"
                           r"checkpoint|unet)([-_.](fp16|fp32|bf16|fp8))?$", re.I)


def _local_entry(path: Path, link: dict[str, Path], catalog_id: Optional[str] = None,
                 display_name: Optional[str] = None,
                 modality: Optional[str] = None) -> CatalogEntry:
    """A catalog entry for a model okuro knows only from its files."""
    from . import lineage as L
    from .fitting import _modality_for

    weights = sorted(n for n in link if _role_for(n) == "weights")
    first = Path(weights[0]).name if weights else path.name
    fmt = Path(first).suffix.lstrip(".").lower() or None
    if display_name is None:
        if path.is_dir():
            display_name = path.name
        else:
            stem = _model_stem(Path(first).name)
            q = _quant_of(stem)
            display_name = (re.sub(rf"[-_.]?{re.escape(q)}$", "", stem, flags=re.I)
                            if q else stem) or stem
            if _GENERIC_STEM.match(display_name):
                # "model.fp16.safetensors" says nothing; its folder names it
                # ("hunyuan3d-dit-v2-0/model.fp16.safetensors").
                display_name = path.parent.name or display_name
    parsed = L.parse(display_name)
    task = L.task_for_family(getattr(parsed, "family", None))
    return CatalogEntry(
        catalog_id=catalog_id or f"local:{path}",
        source="local", source_ref={"path": str(path)},
        display_name=display_name,
        **({"task": task} if task else {}),
        modality=modality or _modality_for(str(path), parsed),
        formats=[CatalogFormat(
            format=fmt, param_b=getattr(parsed, "params_total_b", None),
            engine="llama-server" if fmt == "gguf" else None)])


def _kind_from_weights(entry: CatalogEntry, weights: Path) -> CatalogEntry:
    """``entry`` with the modality its weights' HEADER states — the GGUF
    ``general.architecture`` (or a safetensors fingerprint), read with
    ``mode_classifier.read_header``: the metadata only, never a tensor. The
    entry unchanged when the header names no known kind."""
    from dataclasses import replace

    from . import mode_classifier as C
    from . import modes as M

    claims = C.rung4_header(C.ModeEvidence(source="local",
                                           header=C.read_header(str(weights))))
    modes = M.ordered(c.mode for c in claims)
    modality = M.modality_of(modes)
    if not modality:
        return entry
    return replace(entry, modality=modality, task=modes[0], modes=modes,
                   mode_claims=[c.to_dict() for c in claims])


def _variant_for(entry: CatalogEntry, fmt: Optional[str]) -> CatalogFormat:
    """The entry's variant for THESE files' format (one is made if absent)."""
    same = [f for f in entry.formats if (f.format or "").lower() == (fmt or "")]
    if same:
        v = same[0]
    else:
        base = entry.best_runnable_format or (entry.formats[0] if entry.formats else None)
        v = CatalogFormat(format=fmt, param_b=getattr(base, "param_b", None))
    if v.engine is None and fmt == "gguf":
        from dataclasses import replace

        v = replace(v, engine="llama-server")
    return v


#: Roles a denoiser-only picture model borrows from a tested engine of its family.
_COMPANION_ROLES = ("text_encoder", "vae")


def image_companions(family: str, *, root: Optional[Path] = None) -> Optional[dict]:
    """``{"from": bundle id, "link": {name: file}}`` — the text encoders and
    VAE a TESTED engine of ``family`` already runs with, or None.

    A Flux finetune is usually shipped as the denoiser alone (the user's
    Forge picked the encoders and VAE by hand). The parts are the family's,
    not the finetune's, so the ones an engine of the same family passed its
    test with are the proven choice — never a guess from file names.
    """
    from .bundle import activation_state_of, scan_bundles

    fam = (family or "").lower()
    for b in sorted(scan_bundles(root), key=lambda b: b.id):
        if b.capability != "image" or ((b.prompting or {}).get("family") or "").lower() != fam:
            continue
        if activation_state_of(b.qualification or {}) != "activated":
            continue
        parts = {f.name: (b.path / "files" / f.name).resolve()
                 for f in b.files if f.role in _COMPANION_ROLES}
        roles = {f.role for f in b.files if f.role in _COMPANION_ROLES}
        if roles == set(_COMPANION_ROLES) and all(p.exists() for p in parts.values()):
            return {"from": b.id, "link": parts}
    return None


def adopt_path(target: str, *, source: Optional[str] = None, storage=None,
               root: Optional[Path] = None, hooks=None,
               resolver: Optional[Callable[[str], Optional[CatalogEntry]]] = None,
               queue: bool = True, own: bool = False) -> dict:
    """Make a model already on disk servable: the same bundle a pull writes.

    ``target`` is a path (a weights file or a unit directory) or a store unit
    id (``nvme:text/gguf/Name``). The catalog entry comes from ``source`` when
    given, else from the discovery row a pull of that path would have come
    from, else from the files alone. Then :func:`bundle_for_store_path` —
    symlinks, ingest, serving recipe — exactly as :func:`pull_model` does, so
    adopting a file a pull wrote lands on the pull's bundle id.

    Idempotent. Never downloads a weight file; ``resolver`` (default
    ``discovery.resolve_entry``) and ``hooks`` are the only network calls.

    A GGUF model gets the ONE vision projector whose output width equals its
    embedding width (:func:`okuro.ai_models.projector.pair_projector`), from
    its own unit or anywhere in its store; with one it is adopted as ``vlm``.
    ``queue=False`` writes the bundle without queueing its test.

    A picture model's family is read from its weights. One that holds only
    the denoiser gets the text encoders and VAE of a tested engine of its
    family (:func:`image_companions`); with none on this computer it is
    refused, naming what is missing. ``own=True`` marks the engine as the
    user's own (Make offers it by name; it is never Quick / Best while
    another engine is Ready).
    """
    result: dict = {"ok": False, "target": target}
    path, store_name, rel = _resolve_adopt_target(target)
    if path is None or not path.exists():
        result["reason"] = f"{target}: no such file or unit"
        return result
    result["path"] = str(path)

    link = unit_files(path)
    weights = sorted(n for n in link if _role_for(n) == "weights")
    if not weights:
        result["reason"] = f"{path}: no model weights file here"
        return result
    groups = {_SHARD_RE.sub(lambda m: m["stem"] + m["ext"], Path(n).name)
              for n in weights}
    if len(groups) > 1:
        result["reason"] = (f"{path} holds {len(groups)} models "
                            f"({', '.join(sorted(groups))}) — adopt one file")
        return result
    projector = _pair_projector_into(link, weights)
    if projector is not None:
        result["projector"] = projector
    arch = None
    if len(weights) == 1 and weights[0].lower().endswith(_DIFFUSION_SUFFIXES):
        from .ingest import image_arch_from_weights

        arch = image_arch_from_weights(link[weights[0]])
        if arch["family"] and arch["denoiser_only"]:
            comp = image_companions(arch["family"], root=root)
            if comp is None:
                result["reason"] = (
                    f"{path.name} is only the picture part of a {arch['family']} model: "
                    f"it needs its text encoders and VAE, and no tested "
                    f"{arch['family']} engine on this computer has them to share")
                return result
            link.update({n: p for n, p in comp["link"].items() if n not in link})
            result["companions"] = {"from": comp["from"], "files": sorted(comp["link"])}

    if resolver is None:
        from .discovery import resolve_entry

        def resolver(cid):                       # noqa: E306
            return resolve_entry(cid, storage)

    catalog_id = source
    row = None
    if catalog_id is None:
        row = _discovery_for(path)
        catalog_id = row.get("catalog_id") if row else None
    entry = None
    if catalog_id:
        try:
            entry = resolver(catalog_id)
        except Exception as exc:      # noqa: BLE001 — degrade to the files
            log.warning("could not resolve %s: %s", catalog_id, exc)
            result.setdefault("warnings", []).append(
                f"could not resolve {catalog_id}: {exc}")
    if entry is None:
        entry = _local_entry(path, link, catalog_id=catalog_id,
                             display_name=(row or {}).get("display_name"),
                             modality=(row or {}).get("modality"))
    if (entry.modality or "unknown") == "unknown":
        # The source states no kind (a quant repo without a pipeline_tag):
        # the weights on disk say it themselves, in their header.
        entry = _kind_from_weights(entry, link[weights[0]])
    # A GGUF language model with a projector that FITS it (by embedding width)
    # is a vision model, wherever its file sits; one without is text-only,
    # even under vision/ — it could not see anything.
    if Path(weights[0]).suffix.lower() == ".gguf":
        from dataclasses import replace as _replace

        if projector is not None and entry.modality != "vision":
            entry = _replace(entry, modality="vision", task="vlm")
        elif projector is None and entry.modality == "vision":
            entry = _replace(entry, modality="text", task="chat")
            result.setdefault("warnings", []).append(
                "no vision projector fits this model — adopted as text-only")
    if arch and arch["family"] and entry.modality != "image":
        # The weights are a picture model's, wherever the file sits.
        from dataclasses import replace as _replace

        entry = _replace(entry, modality="image")
    result["catalog_id"] = entry.catalog_id
    result["entry_from"] = ("--source" if source else
                            "discovery" if row else "files")

    fmt = Path(weights[0]).suffix.lstrip(".").lower()
    variant = _variant_for(entry, fmt)
    extra = {"adopted_from": str(path)}
    if own:
        extra["own"] = True
    if store_name:
        extra.update({"store": store_name, "store_path": str(path)})
    try:
        bundle = bundle_for_store_path(entry, variant, link, storage=storage,
                                       root=root, source_extra=extra,
                                       hooks=hooks, queue=queue)
    except Exception as exc:          # noqa: BLE001 — reported, never raised
        result["reason"] = f"bundle not written: {exc}"
        return result
    result["bundle"] = _bundle_summary(bundle)
    result["ok"] = True
    return result


# --- adopt by components: a multi-file model whose files live apart ----------

_ROLE_RE = re.compile(r"^[a-z][a-z0-9_]*$")


def adopt_components(components: dict[str, str], *, bundle_id: str, capability: str,
                     family: Optional[str] = None, display_name: Optional[str] = None,
                     root: Optional[Path] = None, dry_run: bool = False,
                     queue: bool = True, storage=None, hooks=None) -> dict:
    """One bundle for a model made of several files already on disk, each
    named by its ROLE — a two-expert Wan 2.2 I2V A14B is ``unet_high`` +
    ``unet_low`` + ``lora_high`` + ``lora_low`` + ``text_encoder`` + ``vae``.

    The role is the bundle file's ``role`` — the same key a Recipe's
    ``components`` uses, so a Recipe run finds each file by role
    (:mod:`okuro.inference.recipe_components`). Files are SYMLINKED into the
    bundle's ``files/`` under their own names (never copied), through
    :func:`materialize_bundle` — completeness check, ingest, manifest — like
    every pull and adopt. ``family`` seeds ``prompting.family`` when ingest
    reads none from the files.

    ``dry_run`` writes nothing: it returns the bundle that WOULD be written
    (files, roles, sizes, what completeness says). Never raises; ``ok`` +
    ``reason`` report a refusal.
    """
    result: dict = {"ok": False, "bundle_id": bundle_id, "capability": capability,
                    "dry_run": dry_run}
    if not components:
        result["reason"] = "no components given (role=path …)"
        return result
    if not bundle_id or "/" in bundle_id or bundle_id.startswith("."):
        result["reason"] = f"bad bundle id {bundle_id!r}"
        return result
    link: dict[str, Path] = {}
    roles: dict[str, str] = {}
    problems: list[str] = []
    for role, raw in components.items():
        if not _ROLE_RE.match(str(role)):
            problems.append(f"{role!r}: a role is lower-case letters, digits and _")
            continue
        src = Path(str(raw)).expanduser()
        if not src.is_absolute():
            problems.append(f"{role}: {raw} is not an absolute path")
            continue
        if not src.is_file():
            problems.append(f"{role}: {src} — no such file")
            continue
        name = src.name
        if name in link:
            problems.append(f"{role}: {name} is already {roles[name]}'s file name")
            continue
        link[name], roles[name] = src, str(role)
    if problems:
        result["reason"] = "; ".join(problems)
        return result
    base = Path(root) if root is not None else bundles_root()
    files = [BundleFile(name=n, role=roles[n], size_bytes=link[n].stat().st_size)
             for n in link]
    fmt = Path(next(iter(link))).suffix.lstrip(".").lower() or None
    source = {"catalog_id": f"local:components/{bundle_id}", "source": "local",
              "adopted_from": {roles[n]: str(p) for n, p in link.items()},
              "pulled_at_basis": "adopted"}
    bundle = Bundle(id=bundle_id, capability=capability, path=base / bundle_id,
                    display_name=display_name or bundle_id, format=fmt, files=files,
                    source=source, prompting={"family": family} if family else None)
    from .completeness import missing_parts

    result["path"] = str(base / bundle_id)
    result["files"] = [{"role": roles[n], "name": n, "src": str(link[n]),
                        "size_bytes": link[n].stat().st_size} for n in link]
    result["missing"] = missing_parts(bundle)
    result["exists"] = (base / bundle_id / "bundle.json").exists()
    if result["missing"]:
        result["reason"] = "incomplete model — " + "; ".join(result["missing"])
        return result
    if dry_run:
        result["ok"] = True
        return result
    try:
        bundle = materialize_bundle(bundle, link=link, roles=roles, root=base,
                                    storage=storage, hooks=hooks, queue=queue)
    except Exception as exc:          # noqa: BLE001 — reported, never raised
        result["reason"] = f"bundle not written: {exc}"
        return result
    if family and not (bundle.prompting or {}).get("family"):
        bundle.prompting = {**(bundle.prompting or {}), "family": family}
        write_bundle(bundle, root=base)
    result["bundle"] = _bundle_summary(bundle)
    result["ok"] = True
    return result


def _fail_closed(dest: Path, byte_cap, counted_before: int, hf_version: str) -> None:
    """The HF cap counts through the library's progress hook. If a capped
    download finished with MORE bytes on disk than the hook counted, the hook
    did not fire (a library change): the cap cannot be trusted, so the pull
    is over cap — the files stay, the run asks the owner."""
    from .byte_cap import ByteCapExceeded

    on_disk = sum(p.stat().st_size for p in Path(dest).rglob("*")
                  if p.is_file() and ".cache" not in p.relative_to(dest).parts)
    counted = byte_cap.written - counted_before
    if on_disk > counted and counted_before + on_disk > byte_cap.cap_bytes:
        log.warning("byte cap: huggingface_hub %s wrote %d bytes but its progress hook "
                    "counted %d — the cap did not fire; treating the pull as over the cap",
                    hf_version, on_disk, counted)
        raise ByteCapExceeded(counted_before + on_disk, byte_cap.cap_bytes)


def _download_to(entry: CatalogEntry, variant: CatalogFormat, dest: Path,
                 resolved: ResolvedFiles, storage, *, byte_cap=None) -> list[BundleFile]:
    """Fetch the resolved files into ``dest``.

    Both backends resume. HuggingFace does it itself — ``snapshot_download``
    writes through ``.incomplete`` part files and continues them on a rerun.
    Civitai resumes through ``source_http.SourceClient.download``'s ``Range`` request, and
    when the server answers 200 instead of 206 the partial is discarded and
    the file restarts rather than being silently corrupted by an append.

    ``byte_cap`` (O3 = C): the bytes written are counted chunk by chunk and
    the transfer stops with ``ByteCapExceeded`` before passing the cap; part
    files stay on disk (see ``byte_cap``).
    """
    from . import sources as S

    dest.mkdir(parents=True, exist_ok=True)
    src = S.adapter(entry.source)
    if src is None:
        raise AcquisitionError(f"Unsupported source: {entry.source}",
                               error_class="permanent", error_cause="not_acquirable")
    return src.download(entry, resolved, dest, storage, byte_cap=byte_cap)


def _download_hf_patterns(entry: CatalogEntry, patterns: list[str], dest: Path, storage, *,
                          byte_cap=None) -> list[BundleFile]:
    """The Hugging Face transfer (``sources.HuggingFace.download``): the
    repo's files matching ``patterns`` into ``dest`` through
    ``snapshot_download``, the byte cap counted through its progress hook."""
    import huggingface_hub

    from .source_http import hf_errors, hf_identity

    # the one identity (source_http.user_agent's product + version), and
    # failures typed where raised (401/403/404 permanent with their cause)
    kw = dict(hf_identity("model-download"))
    guard = contextlib.nullcontext()
    if byte_cap is not None:
        from .byte_cap import no_xet

        kw["tqdm_class"] = byte_cap.hf_tqdm_class()
        guard = no_xet()
    counted_before = byte_cap.written if byte_cap is not None else 0
    with guard, hf_errors():
        local = huggingface_hub.snapshot_download(
            repo_id=entry.source_ref.get("repo_id"),
            revision=entry.source_ref.get("revision", "main"),
            allow_patterns=patterns,
            local_dir=str(dest),
            token=resolve_token("huggingface", storage),
            **kw,
        )
    if byte_cap is not None:
        _fail_closed(dest, byte_cap, counted_before, huggingface_hub.__version__)
    return _pulled_files(Path(local), patterns)


def _this_pulls_files(files: list, landed_names: list) -> tuple[list, list[str]]:
    """``(files, paths)``: of what a source's download reports, the files
    THIS pull's resolver picked from the source's own listing
    (``landed_names``, their paths under the destination) — whatever the
    download patterns matched in the folder (review N2) — each with its path.
    A file whose source reported its path is matched by it; one reported by
    name only, by its base name (and given the landed path when exactly one
    picked file has that name). No landed names (nothing resolved by
    listing): the files as reported."""
    landed = [str(n) for n in landed_names or []]
    if not landed:
        return list(files), [f.path or f.name for f in files]
    by_base: dict[str, list[str]] = {}
    for n in landed:
        by_base.setdefault(Path(n).name, []).append(n)
    keep, paths = [], []
    for f in files:
        if f.path:
            if f.path in landed:
                keep.append(f)
                paths.append(f.path)
        elif f.name in landed or Path(f.name).name in by_base:
            hits = [f.name] if f.name in landed else by_base[Path(f.name).name]
            keep.append(f)
            paths.append(hits[0] if len(hits) == 1 else f.name)
    return keep, paths


#: Where snapshot_download keeps its own bookkeeping inside ``local_dir``.
_HF_BOOKKEEPING = ".cache"


def _pulled_files(local: Path, patterns: list[str]) -> list[BundleFile]:
    """THIS pull's files under ``local`` (b6): the ones the download's own
    filter selects — huggingface_hub's ``filter_repo_objects`` over the
    files' paths with the same ``patterns`` snapshot_download fetched — each
    with its ``path`` relative to ``local``. A sibling pull's files in the
    same folder and the hub's bookkeeping (``.cache/``) are not this pull's."""
    from huggingface_hub.utils import filter_repo_objects

    files = {f.relative_to(local).as_posix(): f for f in Path(local).rglob("*") if f.is_file()}
    rels = [r for r in sorted(files) if r.split("/", 1)[0] != _HF_BOOKKEEPING]
    keep = list(filter_repo_objects(rels, allow_patterns=patterns))   # as snapshot_download
    return [BundleFile(name=files[r].name, role=_role_for(r),
                       size_bytes=files[r].stat().st_size, path=r) for r in keep]


__all__ = [
    "AcquisitionError", "AcquisitionPlan", "Destination", "FileRefError", "Headroom",
    "ResolvedFiles", "SERVABLE_MODALITIES", "adopt_path", "bucket_for",
    "bundle_for_store_path",
    "bundle_id_for", "capability_for", "check_credentials",
    "check_disk", "check_fit", "destination_for", "headroom_for",
    "headroom_warn_gb", "materialize_bundle", "pick_store", "plan", "pull",
    "pull_model", "unit_files",
    "register_unit", "resolve_files", "results_for", "results_urls",
    "units_under",
    "select_civitai_file", "select_gguf_patterns", "select_image_checkpoint",
    "select_image_components",
]
