# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Is a bundle COMPLETE — does it hold every file its kind of model
#          needs to run? Read when a bundle is written (pull / adopt: a
#          WARNING recorded as source.missing, never a refusal — W7) and
#          before a test is spent on it (activation: the gap is the failure,
#          no GPU load).
# index:
#   def missing_parts        (the one call: list of missing parts, [] = complete)
#   def tree_gaps            (same rules for a model dir / HF snapshot on disk)
#   def file_set_gaps        (same rules for file NAMES not yet downloaded: a plan's pulls)
#   def _shard_gaps          (every -0000k-of-0000n shard present)
#   def _diffusers_gaps      (model_index.json components present)
#   def _split_weight_gaps   (component-dir weights need their encoder + VAE)
#   def _role_gaps           (per-capability required roles: vlm projector, …)
#   def _tts_gaps            (a voice engine's extra roles, by its weights format)
#   def role_kind            (a named component role -> its kind: unet_high -> weights)
# AGENT_HEADER_END -->
"""Completeness of a bundle's file set, read from the files themselves.

No per-model table (DP10). Five generic rules, each from an observable fact.
They are PRIORS (W7): a pull records what they find and goes on — a model
onboarded file by file is incomplete until its last file lands — and the
qualifier refuses a GPU load while a part is still missing.

1. **Shards** — a file named ``<stem>-0000k-of-0000n.<ext>`` promises n
   siblings; every one must be in the bundle. (The 2026-09-25 Qwen-Image pull
   carried shard 1 of 2 and nothing else.)
2. **Diffusers layout** — when the source directory has a ``model_index.json``,
   every weight-bearing component it lists (transformer/unet, text encoders,
   VAE) must have at least one weights file in the bundle.
3. **Split weights** — primary weights that live in a component directory
   (``transformer/`` or ``unet/``) are only a denoiser; the bundle also needs a
   text encoder and a VAE. Video models are always split this way.
4. **Roles** — a vision-language bundle needs its projector.
5. **Voice bank** — a TTS engine whose weights are ONNX (Kokoro-class) reads
   a separate voice bank; a safetensors / torch engine bakes its speakers in.
   Keyed on the weights FORMAT, so a new engine format is a row, not a model.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Optional

_SHARD_RE = re.compile(
    r"^(?P<stem>.+)-(?P<idx>\d{5})-of-(?P<n>\d{5})(?P<ext>\.[A-Za-z0-9]+)$")

#: model_index.json components that hold weights. Tokenizers, schedulers and
#: feature extractors are configs — their absence is caught at load, not here,
#: and they are tiny, so they never make a download "half".
_WEIGHT_COMPONENT_PREFIXES = ("transformer", "unet", "text_encoder", "vae", "prior")

#: Directory names that mark the DENOISER of a split-weight diffusion model.
_DENOISER_DIRS = ("transformer", "unet", "diffusion_models")

#: capability -> roles a complete bundle of that kind must carry.
_REQUIRED_ROLES = {
    "vlm": ("weights", "projector"),
    "video": ("weights", "text_encoder", "vae"),
}


#: TTS weights format -> the roles a voice engine of that format needs beyond
#: its weights (rule 5). A format not listed needs nothing extra.
_TTS_FORMAT_REQUIRES = {"onnx": ("voices",)}


#: Role prefix -> the kind it is. A multi-component bundle names roles by
#: their place in the graph (``unet_high``, ``lora_low``, ``text_encoder``).
_ROLE_KINDS = (("weights", "weights"), ("unet", "weights"), ("diffusion", "weights"),
               ("transformer", "weights"), ("text_encoder", "text_encoder"),
               ("clip_vision", "clip_vision"), ("clip", "text_encoder"),
               ("vae", "vae"), ("lora", "lora"))


def role_kind(role: Optional[str]) -> str:
    """The kind of a bundle file role: ``weights`` / ``text_encoder`` /
    ``vae`` / ``lora`` … for a named component role, else the role itself."""
    r = (role or "").lower()
    for prefix, kind in _ROLE_KINDS:
        if r.startswith(prefix):
            return kind
    return r


def missing_parts(bundle, source_dir: Optional[Path] = None) -> list[str]:
    """What this bundle lacks to run, one line per missing part. ``[]`` = complete.

    ``source_dir`` is the store directory the files came from (a pull's
    destination, an adopt's unit); it defaults to ``bundle.source.store_path``
    when that is a directory. Only read for its ``model_index.json``.
    """
    files = list(getattr(bundle, "files", None) or [])
    names = [f.name for f in files]
    out: list[str] = []
    out += _shard_gaps(names)
    cap = getattr(bundle, "capability", None)
    if cap in ("image", "video"):
        src = source_dir
        if src is None:
            sp = (getattr(bundle, "source", None) or {}).get("store_path")
            src = Path(sp) if sp else None
        if src is not None and Path(src).is_dir():
            out += _diffusers_gaps(names, Path(src))
        out += _split_weight_gaps(files)
    if cap == "tts":
        out += _tts_gaps(files)
    out += _role_gaps(cap, files)
    # one line per fact, stable order
    seen: set[str] = set()
    return [m for m in out if not (m in seen or seen.add(m))]


def tree_gaps(names: list[str], src: Optional[Path] = None) -> list[str]:
    """The same rules for a model DIRECTORY on disk, not a bundle.

    ``names`` are the dir's file names relative to ``src`` (an HF snapshot or
    a flat model dir). Rules 1 + 2 above, plus the weight index a sharded
    checkpoint ships (``*.index.json`` → ``weight_map``): every file the index
    names must be there. Used by the store scan, which had no completeness
    check at all for a unit holding manifests but not their weights.
    """
    out: list[str] = []
    out += _shard_gaps(names)
    if src is not None and Path(src).is_dir():
        out += _diffusers_gaps(names, Path(src))
        out += _index_gaps(names, Path(src))
    seen: set[str] = set()
    return [m for m in out if not (m in seen or seen.add(m))]


def file_set_gaps(names: list[str], capability: Optional[str] = None) -> list[str]:
    """The same rules for a set of file NAMES before any byte moves — the files
    a plan's pulls name. Roles come from each name (``acquire._role_for``).

    For the consent question (W7): what okuro's priors would miss in what is
    about to be downloaded, said to the owner beside the size, never a reason
    to refuse. ``capability`` (when known) adds its required roles.
    """
    from types import SimpleNamespace

    from .acquire import _role_for

    files = [SimpleNamespace(name=n, role=_role_for(n)) for n in names if n]
    if not files:
        return []
    out = _shard_gaps([f.name for f in files])
    weights = [f for f in files if role_kind(f.role) == "weights"]
    if weights and capability in (None, "image", "video"):
        out += _split_weight_gaps(files)
    if weights:
        out += _role_gaps(capability, files)
        if capability == "tts":
            out += _tts_gaps(files)
    seen: set[str] = set()
    return [m for m in out if not (m in seen or seen.add(m))]


def _index_gaps(names: list[str], src: Path) -> list[str]:
    """``model.safetensors.index.json`` promises the files of its weight_map."""
    have = set(names)
    out = []
    for n in names:
        if not n.endswith(".index.json"):
            continue
        try:
            data = json.loads((src / n).read_text())
        except (OSError, ValueError):
            continue
        wm = data.get("weight_map") if isinstance(data, dict) else None
        if not isinstance(wm, dict):
            continue
        parent = str(Path(n).parent)
        want = {(f"{parent}/{f}" if parent not in ("", ".") else f)
                for f in wm.values() if isinstance(f, str)}
        if not want & have and any(_is_weight(x) for x in have):
            # weights are here, none of them indexed: the index is a leftover
            # of another packaging (an exl2/GGUF quant ships the base repo's
            # index beside its own output.safetensors), not a promise
            continue
        missing = sorted(want - have)
        if missing:
            out.append(f"{n}: {len(missing)} of {len(want)} indexed weight file(s) "
                       f"missing (e.g. {missing[0]})")
    return out


_WEIGHT_SUFFIXES = (".safetensors", ".bin", ".gguf", ".pth", ".pt", ".ckpt", ".onnx")


def _is_weight(name: str) -> bool:
    return name.lower().endswith(_WEIGHT_SUFFIXES)


def _shard_gaps(names: list[str]) -> list[str]:
    groups: dict[tuple, set[int]] = {}
    for name in names:
        p = Path(name)
        m = _SHARD_RE.match(p.name)
        if not m:
            continue
        key = (str(p.parent), m["stem"], m["n"], m["ext"])
        groups.setdefault(key, set()).add(int(m["idx"]))
    out = []
    for (parent, stem, n, ext), have in sorted(groups.items()):
        total = int(n)
        missing = [i for i in range(1, total + 1) if i not in have]
        if missing:
            where = f"{parent}/" if parent not in ("", ".") else ""
            out.append(f"{where}{stem}{ext}: shard(s) {', '.join(map(str, missing))} "
                       f"of {total} missing")
    return out


def _diffusers_gaps(names: list[str], src: Path) -> list[str]:
    index = src / "model_index.json"
    try:
        data = json.loads(index.read_text())
    except (OSError, ValueError):
        return []
    out = []
    for comp, spec in data.items():
        if comp.startswith("_") or not isinstance(spec, list):
            continue
        if len(spec) < 2 or spec[1] is None:
            continue  # component deliberately absent in this repo
        if not comp.startswith(_WEIGHT_COMPONENT_PREFIXES):
            continue
        if not any(n.startswith(f"{comp}/") for n in names):
            out.append(f"{comp}: listed in model_index.json, no weights in the bundle")
    return out


def _split_weight_gaps(files) -> list[str]:
    weights = [f for f in files if role_kind(f.role) == "weights"]
    if not weights:
        return ["no weights file"]
    split = any(Path(f.name).parts[0] in _DENOISER_DIRS
                for f in weights if len(Path(f.name).parts) > 1)
    if not split:
        return []
    roles = {role_kind(f.role) for f in files}
    names = [f.name for f in files]
    out = []
    has_te = "text_encoder" in roles or any(n.startswith("text_encoder") for n in names)
    has_vae = "vae" in roles or any(n.startswith("vae/") for n in names)
    if not has_te:
        out.append("text encoder: none in the bundle (the weights are a split denoiser)")
    if not has_vae:
        out.append("VAE: none in the bundle (the weights are a split denoiser)")
    return out


def _role_gaps(cap: Optional[str], files) -> list[str]:
    need = _REQUIRED_ROLES.get(cap or "", ())
    if not need:
        return []
    roles = {role_kind(f.role) for f in files}
    names = [f.name for f in files]
    out = []
    for role in need:
        if role in roles:
            continue
        # a diffusers dir name counts as the role (text_encoder/, vae/)
        if role in ("text_encoder", "vae") and any(n.startswith(role) for n in names):
            continue
        label = {"projector": "vision projector", "text_encoder": "text encoder",
                 "vae": "VAE", "weights": "weights file"}.get(role, role)
        out.append(f"{label}: none in the bundle")
    return out


def _tts_gaps(files) -> list[str]:
    weights = [f for f in files if role_kind(f.role) == "weights"]
    if not weights:
        return ["weights file: none in the bundle"]
    fmt = Path(weights[0].name).suffix.lstrip(".").lower()
    roles = {f.role for f in files}
    return [f"{r}: none in the bundle (a {fmt} voice engine reads it)"
            for r in _TTS_FORMAT_REQUIRES.get(fmt, ()) if r not in roles]


__all__ = ["file_set_gaps", "missing_parts", "tree_gaps", "role_kind"]
