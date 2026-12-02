# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Content identity on BOTH sides of "is this discovery installed?" —
#          the local file index, the remote file manifest (HF ?blobs=true,
#          Civitai versions), the same 2 MiB partial identity computed from
#          HTTP Range reads, and the match ladder that answers the question
#          without a download and without a full-file hash.
# index:
#   def file_identity / def identity_from_chunks   (one identity, two sides)
#   def read_safetensors_header                    (JSON header only)
#   class RemoteFile / def classify_remote_path    (primary vs component)
#   def fetch_manifest / def hf_manifest / def civitai_manifest
#   def hf_remote_identity                          (Range head + tail)
#   class LocalFile / class LocalIndex / def build_local_index / def load_local_index
#   def index_store_files                           (persist model_unit_files)
#   def name_key                                    (packaging-blind name)
#   class Verdict / def match_release               (the ladder)
# AGENT_HEADER_END -->
"""Identity on both sides of the discovery question, without downloading.

The discovery table used to decide "installed" from a NAME (``lineage``) and a
one-way flag. Measured on this host (report 059a82c4): 5 of 7 on-disk models
were offered as new, and 3 of 6 rows marked installed had no files left. The
class fix is to compare CONTENT, which ``store_scan`` already fingerprints:
``compute_identity`` = exact size + sha256 of the first and last 1 MiB. Never a
full-file hash — the standing decision (memory ac42ab83) and the reason is
still true: the biggest file here is 49.6 GB.

The remote side gets the SAME identity for the price of two HTTP Range reads:
``GET /api/models/<repo>?blobs=true`` gives every file's exact size and LFS
sha256, and ``Range: bytes=0-1048575`` + the last 1 MiB give the 2 MiB sample.
An HF cache is cheaper still: its blob filename IS the LFS sha256, so a cached
repo matches at zero I/O.

The ladder, strongest first (``match_release``):

0. ``sha256``          — remote LFS sha256 == an HF-cache blob name here
1. ``size+filename``   — exact size and the same file name
2. ``partial-identity``— exact size, different name, same 2 MiB identity
3. ``header``          — a GGUF / safetensors header names the release
4. ``name``            — the packaging-blind name key matches a local file
                         (other quant / other packaging, not byte-identical)

Only PRIMARY weights decide. A VAE, text encoder, tokenizer, LoRA or upscaler
of a release is a component: the FLUX ``ae.safetensors`` is byte-identical to
the Z-Image VAE on this host, and counting it would make FLUX "installed"
because Z-Image is. A sharded primary counts only when EVERY shard matches.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import struct
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional

log = logging.getLogger("okuro.ai_models.identity")

#: Same sample as ``store_scan.compute_identity`` — the two sides must agree
#: byte for byte or no identity ever matches.
CHUNK = 1024 * 1024

#: A file below this is a config, a tokenizer or a stub — never the model.
MIN_WEIGHT_BYTES = 1024 * 1024

#: Formats that can be the model itself. ``.onnx``, ``.msgpack`` (flax) and
#: OpenVINO ``.bin`` are alternate runtimes of the same weights — a repo that
#: ships them is not "missing" when only the safetensors copy is here.
_PRIMARY_EXTS = (".safetensors", ".gguf", ".ckpt", ".pt", ".pth", ".bin")
_ALT_RUNTIME_RE = re.compile(
    r"(^|/)(openvino_model\.bin|flax_model[^/]*|[^/]*\.msgpack|[^/]*\.onnx(_data)?|"
    r"lm\.binary|training_args\.bin|optimizer\.(pt|bin)|scheduler\.pt|rng_state[^/]*)$",
    re.I)

#: Directories whose weights are PARTS of a pipeline. ``unet`` and
#: ``transformer`` are deliberately absent: those ARE the model.
_COMPONENT_DIRS = (
    "text_encoder", "text_encoders", "tokenizer", "vae", "scheduler",
    "image_encoder", "feature_extractor", "safety_checker", "processor",
    "audio_encoder", "audio_encoders", "clip", "clip_vision", "umt5", "t5",
    "wav2vec", "loras", "lora", "latent_upscale", "model_patches",
    "controlnet", "projector", "mmproj", "image_processor", "upscale_models",
    "embeddings", "keymaps",
)
_COMPONENT_NAME_RE = re.compile(
    r"(^|[_\-.])(vae|ae|clip|clip[_-]?[lg]|t5|t5xxl|umt5|text[_-]?encoders?|"
    r"mmproj|lora|projector|audio[_-]?encoder|wav2vec2?|image[_-]?encoder|"
    r"keymap|controlnet|upscaler|dec|enc|decoder|encoder)([_\-.]|$)", re.I)


# --- one identity, two sides ---------------------------------------------------


def file_identity(path: str) -> Optional[str]:
    """Per-FILE identity of a local file: ``"<file size>:<hash32>"``.

    ``store_scan.compute_identity`` without ``unit_size`` — the unit variant
    folds the whole unit's byte count in, which is right for unit twins and
    wrong for comparing one file against one remote file.
    """
    from .store_scan import compute_identity

    return compute_identity(path)


def identity_from_chunks(size: int, head: bytes, tail: bytes) -> Optional[str]:
    """The same identity from the two 1 MiB samples, wherever they came from.

    Mirrors ``compute_identity``: head = the first ``min(CHUNK, size)`` bytes;
    the tail is hashed only when the file is longer than one chunk, and is then
    the LAST ``CHUNK`` bytes (overlapping the head on a file under 2 MiB).
    """
    if not size or size <= 0:
        return None
    h = hashlib.sha256()
    h.update(head)
    if size > CHUNK:
        h.update(tail)
    return f"{size}:{h.hexdigest()[:32]}"


def identity_hash(identity: Optional[str]) -> Optional[str]:
    """The content half of an identity string (unit or file variant)."""
    if not identity or ":" not in identity:
        return None
    return identity.split(":", 1)[1]


# --- safetensors header (JSON only) ---------------------------------------------

#: A safetensors header is a few hundred KB for the largest models here. 64 MiB
#: bounds a corrupt or hostile length field the way gguf_header bounds GGUF.
MAX_SAFETENSORS_HEADER = 64 * 1024 * 1024


def parse_safetensors_header(blob: bytes) -> Optional[dict]:
    """``{"metadata": {...}, "tensors": n, "layout": <hash>}`` from raw bytes.

    ``blob`` starts at byte 0 of the file. ``layout`` hashes the sorted
    (tensor name, shape) list — dtype-blind, so an fp8 and a bf16 save of the
    same weights share it, and so does every fine-tune of one architecture.
    It is evidence of ARCHITECTURE, never of identity. None when the blob is
    not a safetensors header or is truncated.
    """
    if len(blob) < 8:
        return None
    (n,) = struct.unpack("<Q", blob[:8])
    if n <= 1 or n > MAX_SAFETENSORS_HEADER or len(blob) < 8 + n:
        return None
    try:
        hdr = json.loads(blob[8:8 + n])
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(hdr, dict):
        return None
    meta = hdr.pop("__metadata__", None) or {}
    shapes = sorted((k, tuple(v.get("shape") or ()))
                    for k, v in hdr.items() if isinstance(v, dict))
    layout = hashlib.sha256(repr(shapes).encode()).hexdigest()[:32]
    return {"metadata": meta if isinstance(meta, dict) else {},
            "tensors": len(shapes), "layout": layout, "header_bytes": n}


def read_safetensors_header(path: str) -> Optional[dict]:
    """Read ONLY the JSON header of a local safetensors file (O_NOATIME)."""
    try:
        from .noatime import open_noatime

        with open_noatime(path) as fh:
            first = fh.read(8)
            if len(first) < 8:
                return None
            (n,) = struct.unpack("<Q", first)
            if n <= 1 or n > MAX_SAFETENSORS_HEADER:
                return None
            return parse_safetensors_header(first + fh.read(n))
    except OSError:
        return None


# --- the remote side ---------------------------------------------------------------


@dataclass
class RemoteFile:
    """One file of a release, as its source lists it."""

    path: str
    size: int
    sha256: Optional[str] = None
    role: str = "primary"          # primary | component | other
    size_exact: bool = True        # False for Civitai (sizeKB is rounded)
    identity: Optional[str] = None

    @property
    def name(self) -> str:
        return os.path.basename(self.path)


@dataclass
class Manifest:
    catalog_id: str
    source: str                    # huggingface | civitai
    ref: str                       # repo id / model id
    revision: Optional[str] = None
    files: list[RemoteFile] = field(default_factory=list)
    ok: bool = True
    note: Optional[str] = None

    @property
    def primary(self) -> list[RemoteFile]:
        return [f for f in self.files if f.role == "primary"]


def _is_weight_path(path: str) -> bool:
    low = path.lower()
    if _ALT_RUNTIME_RE.search(low):
        return False
    return low.endswith(_PRIMARY_EXTS)


def is_component_path(path: str) -> bool:
    """Is this (relative) weights path a PART of a pipeline, not the model?"""
    parts = [p.lower() for p in path.replace("\\", "/").split("/") if p]
    if not parts:
        return False
    for d in parts[:-1]:
        if any(d.startswith(c) for c in _COMPONENT_DIRS):
            return True
        if _COMPONENT_NAME_RE.search(d):      # hunyuan3d-vae-v2-0/
            return True
    stem = re.sub(r"\.[a-z0-9]+$", "", parts[-1])
    return bool(_COMPONENT_NAME_RE.search(stem))


def classify_remote_path(path: str, size: int) -> str:
    """``primary`` | ``component`` | ``other`` for one listed file."""
    if size < MIN_WEIGHT_BYTES or not _is_weight_path(path):
        return "other"
    return "component" if is_component_path(path) else "primary"


#: Another runtime's copy of the weights (ONNX, OpenVINO, flax, TFLite,
#: CoreML) — a duplicate beside the repo's own weights, but THE weights of a
#: repo that ships nothing else (transformers.js / onnx-community exports).
_EXPORT_WEIGHTS_RE = re.compile(
    r"(^|/)(openvino_model\.bin|flax_model[^/]*\.msgpack|[^/]*\.onnx(_data)?|"
    r"[^/]*\.tflite|[^/]*\.mlmodel)$", re.I)


def _finish(files: list[RemoteFile]) -> list[RemoteFile]:
    """A repo that IS a component (a VAE repo, a LoRA repo) has no primary
    weights by the rule above; then its components are what it ships. A repo
    that ships only another runtime's weights has neither; then those are its
    weights — else its size is never measured and a guess stands in for it
    (measured 2026-10-25: 17 discovery rows, a 26 MB matting model offered
    as a 6.4 GB download)."""
    if not any(f.role == "primary" for f in files):
        for f in files:
            if f.role == "component":
                f.role = "primary"
    if not any(f.role == "primary" for f in files):
        for f in files:
            if (f.role == "other" and f.size >= MIN_WEIGHT_BYTES
                    and _EXPORT_WEIGHTS_RE.search(f.path)):
                f.role = "primary"
    return files


_HF_API = "https://huggingface.co/api/models"
_HF_RESOLVE = "https://huggingface.co/{repo}/resolve/{rev}/{path}"


def hf_manifest(repo_id: str, *, get_json: Optional[Callable] = None) -> Manifest:
    """``GET /api/models/<repo>?blobs=true`` → every file's size + LFS sha256."""
    from .sources import adapter

    return adapter("huggingface").manifest(repo_id, get_json=get_json)


def hf_manifest_from_record(repo_id: str, data: Any) -> Manifest:
    """A manifest from an HF model record already fetched with ``blobs=true``
    (the D2c metadata read takes the file list from the same response)."""
    from .sources import adapter

    return adapter("huggingface").manifest_from_record(repo_id, data)


def civitai_manifest(model_id: str, *, get_json: Optional[Callable] = None) -> Manifest:
    """Every version's files of one Civitai model. ``sizeKB`` is a float, so
    the size is approximate and never drives a partial-identity read."""
    from .sources import adapter

    return adapter("civitai").manifest(model_id, get_json=get_json)


def civitai_manifest_from_record(model_id: str, data: Any) -> Manifest:
    """A manifest from a Civitai model record already fetched. Each file's
    path is its reference, ``<version id>/<name>`` (ai_models.sources)."""
    from .sources import adapter

    return adapter("civitai").manifest_from_record(model_id, data)


def fetch_manifest(catalog_id: str, *, get_json: Optional[Callable] = None) -> Optional[Manifest]:
    """Manifest for a discovery's catalog_id, or None for an unknown source —
    read by the source's adapter (ai_models.sources), the parser the
    resolver's live listing uses too."""
    from .sources import adapter

    if ":" not in catalog_id:
        return None
    source, ref = catalog_id.split(":", 1)
    a = adapter(source)
    return a.manifest(ref, get_json=get_json) if a is not None else None


def _range(url: str, start: int, end: int, headers: dict, timeout: int = 30) -> Optional[bytes]:
    """Bytes ``start..end`` of ``url`` through THE one client
    (``source_http``): its User-Agent, the token kept on huggingface.co when
    the read redirects to the CDN; a server that ignores Range is refused,
    never read whole."""
    from .source_http import client

    return client("model-identity", timeout=timeout).read_range(url, start, end,
                                                               headers=headers)


def hf_remote_identity(repo_id: str, rf: RemoteFile, revision: Optional[str] = None,
                       *, range_fn: Optional[Callable] = None) -> Optional[str]:
    """The 2 MiB partial identity of a remote HF file, by two Range reads.

    Never more than 2 MiB per file whatever its size; a server that answers a
    Range request with the whole body is refused, not read.
    """
    from .credentials import auth_header

    if not rf.size_exact or rf.size <= 0:
        return None
    fn = range_fn or _range
    url = _HF_RESOLVE.format(repo=repo_id, rev=revision or "main", path=rf.path)
    hdr = auth_header("huggingface")
    head = fn(url, 0, min(CHUNK, rf.size) - 1, hdr)
    if head is None:
        return None
    tail = b""
    if rf.size > CHUNK:
        tail = fn(url, rf.size - CHUNK, rf.size - 1, hdr)
        if tail is None:
            return None
    return identity_from_chunks(rf.size, head, tail)


# --- the local side ---------------------------------------------------------------


@dataclass
class LocalFile:
    unit_id: str
    rel_file: str                  # relative to the unit's own path
    name: str
    size: int
    real_path: str
    sha256: Optional[str] = None   # an HF-cache blob name
    identity: Optional[str] = None

    @property
    def store(self) -> str:
        return self.unit_id.split(":", 1)[0]


@dataclass
class LocalIndex:
    """Weight files of every PRESENT unit, by size and by sha256."""

    files: list[LocalFile] = field(default_factory=list)
    units: dict[str, dict] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.by_size: dict[int, list[LocalFile]] = {}
        self.by_sha: dict[str, list[LocalFile]] = {}
        for f in self.files:
            self._add(f)

    def _add(self, f: LocalFile) -> None:
        self.by_size.setdefault(f.size, []).append(f)
        if f.sha256:
            self.by_sha.setdefault(f.sha256, []).append(f)

    def add(self, f: LocalFile) -> None:
        self.files.append(f)
        self._add(f)

    def near_size(self, size: int, tol: int = 1024) -> list[LocalFile]:
        """Files within ``tol`` bytes — Civitai lists sizes in rounded KB."""
        out: list[LocalFile] = []
        for s, fs in self.by_size.items():
            if abs(s - size) <= tol:
                out.extend(fs)
        return out


_SHA_RE = re.compile(r"^[0-9a-f]{64}$")


def _walk_unit_files(abs_path: str) -> Iterable[tuple[str, str, int, Optional[str]]]:
    """``(rel_file, real_path, size, sha256)`` for the weight files of one unit.

    Stat only — never opens a file. An HF cache dir is read through its
    ``snapshots/`` links (that is where the file NAMES live); the link target
    is the blob, whose name is the LFS sha256. Symlinked files elsewhere are
    followed for their size: a bundle that links into a store does hold that
    file, and dangling links are skipped.
    """
    from .store_scan import _PRUNE_DIRS, _is_model_file

    if os.path.isfile(abs_path):
        try:
            st = os.stat(abs_path)
        except OSError:
            return
        if st.st_size >= MIN_WEIGHT_BYTES:
            yield (os.path.basename(abs_path), os.path.realpath(abs_path),
                   st.st_size, None)
        return
    if not os.path.isdir(abs_path):
        return
    hf_cache = os.path.isdir(os.path.join(abs_path, "blobs")) and \
        os.path.isdir(os.path.join(abs_path, "snapshots"))
    root = os.path.join(abs_path, "snapshots") if hf_cache else abs_path
    seen: set[str] = set()
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [d for d in dirnames if d not in _PRUNE_DIRS and d != "blobs"]
        for fn in filenames:
            if not _is_model_file(fn):
                continue
            p = os.path.join(dirpath, fn)
            try:
                st = os.stat(p)            # follows the link: the blob's size
            except OSError:
                continue                   # dangling link
            if st.st_size < MIN_WEIGHT_BYTES:
                continue
            real = os.path.realpath(p)
            if hf_cache:
                # One file per blob: two snapshots naming the same blob are
                # one file on disk.
                if real in seen:
                    continue
                seen.add(real)
                rel = os.path.relpath(p, root).split(os.sep, 1)[-1]
            else:
                rel = os.path.relpath(p, abs_path)
            blob = os.path.basename(real)
            sha = blob if hf_cache and _SHA_RE.match(blob) else None
            yield rel, real, st.st_size, sha


def _present_units(db, store: Optional[str] = None) -> list[dict]:
    sql = ("SELECT unit_id, name, store, rel_path, size_bytes, status, family, "
           "version, quant, variant_tags, identity FROM model_units "
           "WHERE status != 'missing'")
    params: tuple = ()
    if store:
        sql += " AND store = ?"
        params = (store,)
    return [dict(r) for r in db.fetchall(sql, params)]


def _unit_abs_path(unit: dict) -> Optional[str]:
    from .store_scan import resolve_store

    s = resolve_store(str(unit.get("store") or ""))
    if s is None:
        return None
    return str(s.path / str(unit.get("rel_path") or ""))


def build_local_index(units: list[dict]) -> LocalIndex:
    """Walk every given (present) unit now — the dry-run / no-table path."""
    idx = LocalIndex()
    for u in units:
        idx.units[u["unit_id"]] = u
        p = _unit_abs_path(u)
        if not p:
            continue
        for rel, real, size, sha in _walk_unit_files(p):
            idx.add(LocalFile(u["unit_id"], rel, os.path.basename(rel), size, real, sha))
    return idx


def load_local_index(db) -> LocalIndex:
    """The persisted index (migration 173), present units only."""
    idx = LocalIndex()
    for u in _present_units(db):
        idx.units[u["unit_id"]] = u
    rows = db.fetchall(
        "SELECT f.unit_id, f.rel_file, f.name, f.size_bytes, f.real_path, "
        "f.sha256, f.file_identity FROM model_unit_files f "
        "JOIN model_units u ON u.unit_id = f.unit_id WHERE u.status != 'missing'")
    for r in rows:
        idx.add(LocalFile(r["unit_id"], r["rel_file"], r["name"], int(r["size_bytes"]),
                          r["real_path"] or "", r["sha256"], r["file_identity"]))
    return idx


def index_store_files(store: str, db=None) -> dict:
    """Refresh ``model_unit_files`` for one store's present units (stat only).

    A cached ``file_identity`` survives when the file's size is unchanged — the
    same rule store_scan applies to unit identities: bytes do not change under
    a path that kept its size, and re-reading 2 MiB per file every day to
    confirm it is the no-op the standing decision forbids.
    """
    from okuro.db import get_db

    db = db or get_db()
    units = _present_units(db, store)
    old = {(r["unit_id"], r["rel_file"]): (r["size_bytes"], r["file_identity"])
           for r in db.fetchall(
               "SELECT unit_id, rel_file, size_bytes, file_identity "
               "FROM model_unit_files WHERE unit_id LIKE ?", (f"{store}:%",))}
    rows: list[tuple] = []
    for u in units:
        p = _unit_abs_path(u)
        if not p:
            continue
        for rel, real, size, sha in _walk_unit_files(p):
            prev = old.get((u["unit_id"], rel))
            ident = prev[1] if prev and prev[0] == size else None
            rows.append((u["unit_id"], rel, os.path.basename(rel), size, sha, ident, real))
    with db.write() as conn:
        conn.execute("DELETE FROM model_unit_files WHERE unit_id LIKE ?", (f"{store}:%",))
        conn.executemany(
            "INSERT OR REPLACE INTO model_unit_files (unit_id, rel_file, name, "
            "size_bytes, sha256, file_identity, real_path, indexed_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, datetime('now'))", rows)
    return {"store": store, "units": len(units), "files": len(rows)}


# --- packaging-blind name -----------------------------------------------------------

#: Tokens that describe PACKAGING (precision, quant, container, repackager),
#: never which model it is. Dropped before two names are compared.
_PACKAGING_TOKENS = frozenset({
    "fp8", "fp16", "fp32", "bf16", "f16", "f32", "int8", "int4", "nf4", "nvfp4",
    "fp4", "e4m3fn", "e5m2", "scaled", "mixed", "fp8mixed", "convrot", "gguf",
    "safetensors", "diffusers", "comfy", "comfyui", "ggml", "awq", "gptq",
    "exl2", "mlx", "onnx", "pruned", "ema", "emaonly", "split", "files",
    "model", "weights", "ud", "imatrix", "i1", "hf",
})
_QUANT_RE = re.compile(r"(?<![a-z0-9])(i?q\d+(_[a-z0-9]+)*|w\d+a\d+|\d+bit|\d+bpw)(?![a-z0-9])")
_SHARD_RE = re.compile(r"[-_.]\d{1,5}[-_]of[-_]\d{1,5}")
_EXT_RE = re.compile(r"\.(safetensors|gguf|ckpt|pth?|bin)$")
_ACTIVE_RE = re.compile(r"^a(\d+(?:p\d+)?b)$")   # MoE "A14B" == active params
#: A two-expert model (Wan 2.2 A14B) is often packaged as two files, one per
#: expert. The halves name the same model; the name rung then requires BOTH.
_EXPERT_RE = re.compile(r"(?<![a-z0-9])(high|low)_noise(?![a-z0-9])")


def name_key(name: str) -> str:
    """A name with packaging removed: ``krea2_turbo_fp8_scaled.safetensors``
    and ``krea/Krea-2-Turbo`` both become ``krea2turbo``.

    Versions survive (``RealVisXL_V5.0`` ≠ ``V4.0``; ``v1.5`` ≠ ``v1``), so a
    key match is a claim about the model, not about one file.
    """
    s = str(name or "").lower().strip()
    s = s.rsplit("/", 1)[-1]
    s = _EXT_RE.sub("", s)
    s = _SHARD_RE.sub("", s)
    s = _QUANT_RE.sub(" ", s.replace("-", "_").replace(".", "_"))
    s = _EXPERT_RE.sub(" ", s)
    toks = [t for t in re.split(r"[^a-z0-9]+", s) if t]
    out = []
    for t in toks:
        if t in _PACKAGING_TOKENS:
            continue
        m = _ACTIVE_RE.match(t)
        out.append(m.group(1) if m else t)
    return "".join(out)


# --- the ladder -----------------------------------------------------------------------

RUNG_SHA = "sha256"
RUNG_SIZE_NAME = "size+filename"
RUNG_PARTIAL = "partial-identity"
RUNG_HEADER = "header"
RUNG_NAME = "name"

#: Confidence reported per rung. The first three are content; header is the
#: file's own claim about itself; name is the weakest and says so.
RUNG_CONFIDENCE = {RUNG_SHA: 1.0, RUNG_SIZE_NAME: 0.95, RUNG_PARTIAL: 0.99,
                   RUNG_HEADER: 0.8, RUNG_NAME: 0.6}


@dataclass
class Verdict:
    state: str                         # present | absent | unknown
    rung: Optional[str] = None
    unit_id: Optional[str] = None
    units: list[str] = field(default_factory=list)
    evidence: str = ""
    confidence: float = 0.0
    matched: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"state": self.state, "rung": self.rung, "unit_id": self.unit_id,
                "units": self.units, "evidence": self.evidence,
                "confidence": self.confidence, "matched": self.matched}


def _group_key(path: str) -> str:
    from .store_scan import _shard_group

    d = os.path.dirname(path)
    g = _shard_group(os.path.basename(path))
    return f"{d}/{g}" if g else path


def _pick_unit(units: Iterable[str]) -> Optional[str]:
    """Prefer a store unit over a bundle (the bundle is a view onto it), and a
    hot store over raid — the copy that is used."""
    us = sorted(set(units), key=lambda u: (u.startswith("bundles:"),
                                           u.startswith("raid:"), u))
    return us[0] if us else None


#: File names that say nothing about WHICH model they hold. Every diffusers
#: fine-tune ships ``unet/diffusion_pytorch_model.safetensors`` at the SAME
#: byte size as its base — measured: SDXL-base and RealVisXL V4 both
#: 10,270,077,736 bytes. For these, size + name is no evidence; only the
#: content sample decides.
_GENERIC_NAME_RE = re.compile(
    r"^(diffusion_pytorch_model|model|pytorch_model|consolidated|adapter_model|"
    r"diffusion_model|weights|checkpoint)([.\-_][a-z0-9.\-_]*)?\.(safetensors|bin|pt|pth|ckpt|gguf)$",
    re.I)


def is_generic_name(name: str) -> bool:
    return bool(_GENERIC_NAME_RE.match(os.path.basename(name)))


def _match_file(rf: RemoteFile, idx: LocalIndex, *,
                remote_identity: Optional[Callable[[RemoteFile], Optional[str]]],
                local_identity: Callable[[LocalFile], Optional[str]],
                allow_partial: bool) -> list[tuple[LocalFile, str]]:
    hits: list[tuple[LocalFile, str]] = []
    if rf.sha256:
        for lf in idx.by_sha.get(rf.sha256.lower(), []):
            hits.append((lf, RUNG_SHA))
    if hits:
        return hits
    cands = idx.by_size.get(rf.size, []) if rf.size_exact else idx.near_size(rf.size)
    same_name = [lf for lf in cands if lf.name.lower() == rf.name.lower()]
    if same_name and not is_generic_name(rf.name):
        return [(lf, RUNG_SIZE_NAME) for lf in same_name]
    if not (allow_partial and rf.size_exact and cands and remote_identity):
        return []
    rid = rf.identity or remote_identity(rf)
    if not rid:
        return []
    rf.identity = rid
    for lf in cands:
        lid = lf.identity or local_identity(lf)
        if lid:
            lf.identity = lid
        if lid and lid == rid:
            hits.append((lf, RUNG_PARTIAL))
    return hits


def _local_identity(lf: LocalFile) -> Optional[str]:
    return file_identity(lf.real_path) if lf.real_path else None


def _header_claims(lf: LocalFile, repo: str, key: str) -> Optional[str]:
    """What a local file's own header says about which release it is."""
    low = lf.name.lower()
    if low.endswith(".gguf"):
        from .gguf_header import read_kv

        kv = read_kv(lf.real_path) or {}
        for k, v in kv.items():
            if not isinstance(v, str):
                continue
            if (k.endswith(".repo_url") or k.endswith(".repository")) and \
                    repo.lower() in v.lower():
                return f"gguf {k} = {v}"
        nm = kv.get("general.name")
        if isinstance(nm, str) and key and len(key) >= 6:
            nk = name_key(nm)
            if nk == key or (nk.endswith(key) and len(nk) - len(key) <= 8):
                return f"gguf general.name = {nm!r}"
        return None
    if low.endswith(".safetensors"):
        hdr = read_safetensors_header(lf.real_path) or {}
        meta = hdr.get("metadata") or {}
        for k in ("modelspec.title", "name", "model_name", "base_model"):
            v = meta.get(k)
            if isinstance(v, str) and (repo.lower() in v.lower()
                                       or (key and name_key(v) == key)):
                return f"safetensors __metadata__ {k} = {v!r}"
    return None


def _where(lf: LocalFile) -> str:
    """``unit_id`` for a single-file unit, else ``unit_id/rel_file``."""
    if lf.unit_id.endswith("/" + lf.rel_file) or lf.unit_id.endswith(":" + lf.rel_file):
        return lf.unit_id
    return f"{lf.unit_id}/{lf.rel_file}"


def _variant_tags(name: str) -> frozenset:
    from .lineage import IDENTITY_VARIANT_TAGS, parse

    try:
        return frozenset(parse(name).variant_tags) & IDENTITY_VARIANT_TAGS
    except Exception:  # noqa: BLE001 — an unparseable name has no tags
        return frozenset()


def _release_name(catalog_id: str, display_name: Optional[str]) -> str:
    """The name a release is matched by: its repo id where the source's
    repo id names it (``Source.names_release``), else its display name."""
    from .sources import source_of

    ref = catalog_id.split(":", 1)[-1]
    src = source_of(catalog_id)
    if src is not None and src.names_release:
        return ref
    return display_name or ref


def match_release(catalog_id: str, display_name: Optional[str],
                  manifest: Optional[Manifest], idx: LocalIndex, *,
                  remote_identity: Optional[Callable[[RemoteFile], Optional[str]]] = None,
                  local_identity: Callable[[LocalFile], Optional[str]] = _local_identity,
                  header_fn: Callable = _header_claims,
                  family: Optional[str] = None) -> Verdict:
    """Is this release on disk here? Walks the ladder; stops at the first proof.

    ``remote_identity`` is the network seam (None = no Range reads). The verdict
    is ``unknown`` only when there is no manifest AND no header/name proof —
    absence is never claimed from a source that did not answer.
    """
    release = _release_name(catalog_id, display_name)
    key = name_key(release)
    repo = catalog_id.split(":", 1)[-1]

    # --- 0-2: content, primary weights only, a group only when complete ------
    primary_bytes: Optional[int] = None
    if manifest is not None and manifest.ok and manifest.primary:
        groups: dict[str, list[RemoteFile]] = {}
        for rf in manifest.primary:
            groups.setdefault(_group_key(rf.path), []).append(rf)
        primary_bytes = min(sum(f.size for f in g) for g in groups.values())
        order = [RUNG_SHA, RUNG_PARTIAL, RUNG_SIZE_NAME]
        best: Optional[tuple[int, Verdict]] = None
        for members in groups.values():
            found: list[tuple[RemoteFile, LocalFile, str]] = []
            complete = True
            for rf in members:
                hits = _match_file(rf, idx, remote_identity=remote_identity,
                                   local_identity=local_identity, allow_partial=True)
                if not hits:
                    complete = False
                    break
                found.extend((rf, lf, rung) for lf, rung in hits)
            if not complete:
                continue
            # A group proves only as much as its weakest member's rung.
            weakest = max({r for _, _, r in found}, key=order.index)
            units = sorted({lf.unit_id for _, lf, _ in found})
            unit = _pick_unit(units)
            v = Verdict(
                state="present", rung=weakest, unit_id=unit, units=units,
                confidence=RUNG_CONFIDENCE[weakest],
                evidence=(f"{weakest}: {members[0].path}"
                          + (f" (+{len(members) - 1} shard(s))" if len(members) > 1 else "")
                          + f" = {unit}"),
                matched=[{"remote": rf.path, "unit": lf.unit_id,
                          "file": lf.rel_file, "rung": r} for rf, lf, r in found])
            size = sum(f.size for f in members)
            # The BIGGEST present group is the model the row is about; a small
            # extra file of the same repo is not what "installed" names.
            if best is None or size > best[0]:
                best = (size, v)
        if best is not None:
            return best[1]

    # --- 3: a local header names this release --------------------------------
    # A header can only claim what its converter wrote: a fine-tune converted
    # to GGUF keeps the BASE model's general.name (measured: an abliterated
    # Qwen3-8B build reads "Qwen3 8B"). So the variant tags of the file's own
    # name must agree with the release's, exactly as on the name rung.
    tags = _variant_tags(release)
    fam_units = {u for u, row in idx.units.items()
                 if family and row.get("family") == family}
    cands = [lf for lf in idx.files
             if lf.unit_id in fam_units and not is_component_path(lf.rel_file)
             and lf.name.lower().endswith((".gguf", ".safetensors"))
             and _variant_tags(lf.name) == tags
             and _variant_tags(str((idx.units.get(lf.unit_id) or {}).get("name") or "")) == tags]
    # Closest names first, then biggest: the bounded read budget goes to the
    # likeliest files.
    cands.sort(key=lambda lf: (key not in name_key(lf.name), -lf.size))
    for lf in cands[:24]:             # bound the reads on a big family
        claim = header_fn(lf, repo, key)
        if claim:
            return Verdict(state="present", rung=RUNG_HEADER, unit_id=lf.unit_id,
                           units=[lf.unit_id], confidence=RUNG_CONFIDENCE[RUNG_HEADER],
                           evidence=f"header: {claim} in {_where(lf)}",
                           matched=[{"unit": lf.unit_id, "file": lf.rel_file,
                                     "rung": RUNG_HEADER}])

    # --- 4: the packaging-blind name -----------------------------------------
    if key and len(key) >= 5:
        floor = max(64 * 1024 * 1024, int(0.2 * primary_bytes) if primary_bytes else 0)
        hits: list[LocalFile] = []
        for lf in idx.files:
            if lf.size < floor or is_component_path(lf.rel_file) \
                    or is_component_path(lf.unit_id.split(":", 1)[-1]):
                continue
            unit = idx.units.get(lf.unit_id) or {}
            names = {lf.name, str(unit.get("name") or "")}
            if not any(name_key(n) == key for n in names if n):
                continue
            if _variant_tags(lf.name) != tags:
                continue
            hits.append(lf)
        # Expert halves: one half on disk is not the model.
        halves = {m.group(1) for lf in hits
                  for m in [_EXPERT_RE.search(lf.name.lower().replace("-", "_")
                                              .replace(".", "_"))] if m}
        if halves and halves != {"high", "low"}:
            hits = []
        if hits:
            units = sorted({lf.unit_id for lf in hits})
            u = _pick_unit(units)
            lf0 = next(lf for lf in hits if lf.unit_id == u)
            return Verdict(state="present", rung=RUNG_NAME, unit_id=u, units=units,
                           confidence=RUNG_CONFIDENCE[RUNG_NAME],
                           evidence=(f"name: {lf0.name} in {u} — same model, other "
                                     f"packaging (not byte-identical)"),
                           matched=[{"unit": lf.unit_id, "file": lf.rel_file,
                                     "rung": RUNG_NAME} for lf in hits])

    if manifest is not None and manifest.ok:
        n = len(manifest.primary)
        return Verdict(state="absent",
                       evidence=(f"none of {n} primary weight file(s) is on disk "
                                 f"(sha256 / size+name / 2 MiB identity), no header "
                                 f"or name match"))
    return Verdict(state="unknown",
                   evidence=(manifest.note if manifest is not None
                             else "no manifest for this source") or "")


__all__ = [
    "CHUNK",
    "LocalFile",
    "LocalIndex",
    "Manifest",
    "RemoteFile",
    "Verdict",
    "build_local_index",
    "civitai_manifest",
    "classify_remote_path",
    "fetch_manifest",
    "file_identity",
    "hf_manifest",
    "hf_remote_identity",
    "identity_from_chunks",
    "index_store_files",
    "is_component_path",
    "load_local_index",
    "match_release",
    "name_key",
    "parse_safetensors_header",
    "read_safetensors_header",
]
