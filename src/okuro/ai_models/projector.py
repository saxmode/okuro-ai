# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Pair a GGUF language model with the vision projector (mmproj) that
#          actually fits it — proven by the GGUF headers, not guessed by name.
# index:
#   def embedding_length     (LLM: <arch>.embedding_length)
#   def projection_dim       (mmproj: clip.vision.projection_dim)
#   def candidates           (every mmproj*.gguf in the store the model lives in)
#   def pair_projector       (the one call: best matching projector or None)
# AGENT_HEADER_END -->
"""Vision projector pairing by embedding dimension AND model family.

A projector maps image features into the language model's embedding space, so
its output width (``clip.vision.projection_dim``) MUST equal the model's
``<arch>.embedding_length``. That single header fact is what separates a
working pair from a broken one. It is the rule tm-inference lacked: it paired
``Qwen3VL-8B-Instruct`` (embedding 4096) with the 30B projector (projection
2048) because both names contain "VL" — measured 2026-09-26.

Width is necessary, not sufficient: the projector must also come from the
model's family (:func:`same_family`) — a text-only model whose width happens
to match a vision projector is not a vision model.

Among projectors that fit, the name closest to the model's wins (the same
directory, then the larger file, break ties), so a model is not handed a
sibling family's projector that merely shares a width.
"""

from __future__ import annotations

import difflib
import os
import re
from pathlib import Path
from typing import Optional

_QUANT_TAIL = re.compile(
    r"[-_.](i\d-)?(IQ\d+_[A-Z0-9_]+|Q\d+_[A-Z0-9_]+|Q\d+_\d+|F16|BF16|F32|q\d+_\d+)$", re.I)
_PRUNE = {".git", "__pycache__", "node_modules", "site-packages", ".cache", "venvs"}


def _kv(path: Path) -> dict:
    from .gguf_header import read_kv

    try:
        return read_kv(str(path)) or {}
    except Exception:  # noqa: BLE001 — an unreadable header pairs nothing
        return {}


def embedding_length(path: Path) -> Optional[int]:
    """The language model's embedding width, from its GGUF header."""
    kv = _kv(path)
    arch = kv.get("general.architecture")
    if not arch or arch == "clip":
        return None
    val = kv.get(f"{arch}.embedding_length")
    return int(val) if isinstance(val, int) else None


def projection_dim(path: Path) -> Optional[int]:
    """A vision projector's output width, or None if ``path`` is not one."""
    kv = _kv(path)
    if kv.get("general.architecture") != "clip" or not kv.get("clip.has_vision_encoder"):
        return None
    val = kv.get("clip.vision.projection_dim")
    return int(val) if isinstance(val, int) else None


#: Release-variant words: a projector is shared by every variant of one base
#: model (Instruct / Thinking / an abliterated repack), so these say nothing
#: about which vision tower fits and are dropped before names are compared.
_VARIANT_WORDS = ("instruct", "thinking", "chat", "base", "abliterated",
                  "uncensored", "huihui", "qat", "it", "ud")


def _norm(name: str) -> str:
    stem = Path(name).name
    if stem.lower().endswith(".gguf"):
        stem = stem[:-5]
    stem = re.sub(r"^mmproj[-_]?", "", stem, flags=re.I)
    stem = _QUANT_TAIL.sub("", stem)
    parts = [p for p in re.split(r"[^a-z0-9]+", stem.lower())
             if p and p not in _VARIANT_WORDS]
    return "".join(parts)


_SIZE_TOKEN = re.compile(r"^\d+(?:\.\d+)?[bm]$")


def _tokens(name: str) -> list[str]:
    stem = Path(name).name
    if stem.lower().endswith(".gguf"):
        stem = stem[:-5]
    stem = re.sub(r"^mmproj[-_]?", "", stem, flags=re.I)
    stem = _QUANT_TAIL.sub("", stem)
    return [t for t in re.split(r"[^a-z0-9]+", stem.lower())
            if t and t not in _VARIANT_WORDS]


def family(name: str) -> str:
    """A model's family: its name up to the first size token, joined.

    ``Qwen3VL-8B-Instruct`` -> ``qwen3vl``, ``Qwen3.6-35B-A3B`` -> ``qwen36``,
    ``gemma-4-31B-it`` -> ``gemma4``, ``Huihui-Qwen3-8B`` -> ``huihuiqwen3``.
    A name without a size token is its whole (variant-free) name.
    """
    out = []
    for t in _tokens(name):
        if _SIZE_TOKEN.match(t):
            break
        out.append(t)
    return "".join(out)


def same_family(model_name: str, projector_name: str) -> bool:
    """Does the projector belong to the model's family?

    WIDTH IS NOT ENOUGH (measured 2026-09-26): a text-only Llama-3.1-8B,
    Mistral-7B and Qwen3-8B all have a 4096-wide embedding, exactly the
    Qwen3VL-8B projector's output, and a width-only rule turned all three into
    "vision" models. The projector's family (``qwen3vl``) must appear in the
    model's own family (``huihuiqwen3vl`` yes, ``huihuiqwen3`` no) — a vendor
    prefix on a repack is allowed, a different family is not.
    """
    fam = family(projector_name)
    return bool(fam) and fam in family(model_name)


def candidates(model_path: Path, search_root: Optional[Path] = None) -> list[Path]:
    """Every ``mmproj*.gguf`` under ``search_root`` (default: the declared
    model store that holds the model, else the model's own directory)."""
    model_path = Path(model_path)
    root = search_root
    if root is None:
        try:
            from .store_scan import configured_stores

            for s in configured_stores():
                sp = Path(os.path.realpath(s.path))
                if str(model_path.resolve()).startswith(str(sp) + os.sep):
                    root = sp
                    break
        except Exception:  # noqa: BLE001 — no store config: the model's dir
            root = None
    root = Path(root) if root is not None else model_path.parent
    out: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [d for d in dirnames if d not in _PRUNE and not d.startswith(".")]
        for fn in filenames:
            if fn.lower().startswith("mmproj") and fn.lower().endswith(".gguf"):
                out.append(Path(dirpath) / fn)
    return sorted(out)


def pair_projector(model_path: Path, *, search_root: Optional[Path] = None,
                   pool: Optional[list[Path]] = None) -> Optional[dict]:
    """The projector that fits ``model_path``, or None.

    Returns ``{"path", "projection_dim", "embedding_length", "name_score",
    "rejected": [...]}`` — ``rejected`` lists every candidate whose width did
    not match, so a caller can say WHY a tempting name was refused.
    """
    model_path = Path(model_path)
    width = embedding_length(model_path)
    if width is None:
        return None
    pool = pool if pool is not None else candidates(model_path, search_root)
    target = _norm(model_path.name)
    fits, rejected = [], []
    for p in pool:
        dim = projection_dim(p)
        if dim is None:
            continue
        if dim != width:
            rejected.append({"path": str(p), "projection_dim": dim,
                             "why": "width differs"})
            continue
        if not same_family(model_path.name, p.name):
            rejected.append({"path": str(p), "projection_dim": dim,
                             "why": "another model family"})
            continue
        score = difflib.SequenceMatcher(None, target, _norm(p.name)).ratio()
        same_dir = p.parent.resolve() == model_path.parent.resolve()
        try:
            size = p.stat().st_size
        except OSError:
            size = 0
        fits.append((same_dir, round(score, 3), size, p))
    if not fits:
        return None
    fits.sort(key=lambda t: (t[1], t[0], t[2]), reverse=True)
    same_dir, score, _size, best = fits[0]
    return {"path": str(best), "projection_dim": width, "embedding_length": width,
            "name_score": score, "same_dir": same_dir, "rejected": rejected}


__all__ = ["candidates", "embedding_length", "family", "pair_projector",
           "projection_dim", "same_family"]
