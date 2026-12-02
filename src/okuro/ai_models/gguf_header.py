# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Read ONLY the key/value metadata header of a GGUF file — never a
#          tensor — so KV-cache arithmetic can be exact instead of guessed.
# index:
#   def read_kv          (the parser; returns the scalar KV map)
#   def _kv_tensor_layers (tensor-info walk: which blocks carry attn_k)
#   def kv_layout        (per-layer KV geometry: hybrid + sliding-window aware)
#   def attention_dims   (the numbers fitting.py actually wants)
# AGENT_HEADER_END -->
"""A pure-Python reader for the GGUF metadata header.

``ingest.read_gguf_metadata`` already reads GGUF, through the ``gguf`` package
and ``GGUFReader``. This module exists beside it for two reasons, neither of
them a duplication of that job:

**No dependency.** ``gguf`` is an optional extra. The fit function runs on
every unit in the inventory, including on a host that never installed it, and
a fit that silently degrades to a heuristic because an import failed is a
worse answer than one that says which basis it used.

**It stops at the tensors.** ``GGUFReader`` memory-maps the file and indexes
every tensor's info block. This reads the header, walks the KV section, and
returns — it never seeks past the metadata, never touches tensor data, and
caps how far it will read. That is what makes it safe to run across a cold
store of spinning disks, which is the same constraint that shaped P1's
stat-only walk.

Format (GGUF v2/v3, little-endian): magic ``GGUF``, ``uint32`` version,
``uint64`` tensor count, ``uint64`` KV count, then that many ``(key, type,
value)`` triples, then one info record per tensor (name, dims, type,
offset). ``read_kv(tensors=True)`` also walks those info records — names
only, a few dozen bytes each — because WHICH blocks carry an ``attn_k``
tensor is the one fact a hybrid model's KV cache depends on and no KV key
states. Tensor DATA is still never read.
"""

from __future__ import annotations

import logging
import re
import struct
from typing import Any, Optional

log = logging.getLogger("okuro.ai_models.gguf_header")

GGUF_MAGIC = b"GGUF"

#: Give up rather than read further. A model's KV metadata is kilobytes plus a
#: tokenizer vocabulary; 64 MiB is far past any real header and bounds the cost
#: of a corrupt or hostile file to something a cold store can absorb.
MAX_HEADER_BYTES = 64 * 1024 * 1024

# GGUF value type ids.
_UINT8, _INT8, _UINT16, _INT16, _UINT32, _INT32 = 0, 1, 2, 3, 4, 5
_FLOAT32, _BOOL, _STRING, _ARRAY, _UINT64, _INT64, _FLOAT64 = 6, 7, 8, 9, 10, 11, 12

_FIXED = {
    _UINT8: ("<B", 1), _INT8: ("<b", 1),
    _UINT16: ("<H", 2), _INT16: ("<h", 2),
    _UINT32: ("<I", 4), _INT32: ("<i", 4),
    _FLOAT32: ("<f", 4), _BOOL: ("<?", 1),
    _UINT64: ("<Q", 8), _INT64: ("<q", 8), _FLOAT64: ("<d", 8),
}

#: Arrays longer than this are skipped without materialising. A tokenizer
#: vocabulary is ~150k strings and nothing here wants it; keeping the elements
#: would turn a metadata read into a megabyte of garbage per unit.
_ARRAY_KEEP_MAX = 64


class _Cursor:
    """A bounded forward reader over the header."""

    def __init__(self, fh):
        self._fh = fh
        self.read_bytes = 0

    def take(self, n: int) -> bytes:
        if n < 0 or self.read_bytes + n > MAX_HEADER_BYTES:
            raise ValueError("gguf header exceeds the read cap")
        b = self._fh.read(n)
        if len(b) != n:
            raise ValueError("gguf header truncated")
        self.read_bytes += n
        return b

    def skip(self, n: int) -> None:
        if n < 0 or self.read_bytes + n > MAX_HEADER_BYTES:
            raise ValueError("gguf header exceeds the read cap")
        self._fh.seek(n, 1)
        self.read_bytes += n

    def scalar(self, vtype: int) -> Any:
        fmt, size = _FIXED[vtype]
        return struct.unpack(fmt, self.take(size))[0]

    def string(self) -> str:
        n = struct.unpack("<Q", self.take(8))[0]
        return self.take(n).decode("utf-8", "replace")

    def skip_string(self) -> None:
        n = struct.unpack("<Q", self.take(8))[0]
        self.skip(n)

    def value(self, vtype: int) -> Any:
        if vtype in _FIXED:
            return self.scalar(vtype)
        if vtype == _STRING:
            return self.string()
        if vtype == _ARRAY:
            elem = struct.unpack("<I", self.take(4))[0]
            count = struct.unpack("<Q", self.take(8))[0]
            if count <= _ARRAY_KEEP_MAX and elem in _FIXED:
                return [self.scalar(elem) for _ in range(count)]
            # Skip wholesale. A fixed-width element array is one seek; a string
            # array has to be walked, because only each element's own length
            # prefix says how long it is.
            if elem in _FIXED:
                self.skip(_FIXED[elem][1] * count)
            elif elem == _STRING:
                for _ in range(count):
                    self.skip_string()
            else:
                raise ValueError(f"unsupported gguf array element type {elem}")
            return None
        raise ValueError(f"unsupported gguf value type {vtype}")


def read_kv(path: str, *, tensors: bool = False) -> Optional[dict]:
    """The scalar key/value metadata of a GGUF file, or None.

    Returns None — never raises — when the file is not GGUF, is truncated, or
    uses a construct this reader does not know. A fit that falls back to the
    param heuristic is a correct answer with a weaker basis; an exception in a
    store walk is not.

    ``tensors=True`` also walks the tensor-info records that follow the KV
    section and adds ``_kv_tensor_layers``: the sorted block indices that own
    an ``attn_k`` tensor. A failure in that walk drops only that key — the KV
    map already read is still returned.
    """
    try:
        from .noatime import open_noatime

        with open_noatime(path) as fh:     # a header read is not a use (space_other)
            cur = _Cursor(fh)
            if cur.take(4) != GGUF_MAGIC:
                return None
            version = struct.unpack("<I", cur.take(4))[0]
            if version not in (1, 2, 3):
                log.debug("gguf %s: unsupported version %s", path, version)
                return None
            tensor_count = struct.unpack("<Q", cur.take(8))[0]
            kv_count = struct.unpack("<Q", cur.take(8))[0]
            if kv_count > 100_000:
                return None
            out: dict[str, Any] = {
                "_gguf_version": version,
                "_tensor_count": tensor_count,
            }
            for _ in range(kv_count):
                key = cur.string()
                vtype = struct.unpack("<I", cur.take(4))[0]
                val = cur.value(vtype)
                if val is not None:
                    out[key] = val
            if tensors:
                try:
                    out["_kv_tensor_layers"] = _kv_tensor_layers(cur, tensor_count)
                except (ValueError, struct.error) as exc:
                    log.debug("gguf tensor infos unreadable for %s: %s", path, exc)
            return out
    except (OSError, ValueError, struct.error) as exc:
        log.debug("gguf header unreadable for %s: %s", path, exc)
        return None


#: A block owns a KV cache exactly when it has a K projection. Recurrent
#: blocks (Gated DeltaNet, Mamba, short-conv) have none, and a fused
#: ``attn_qkv`` is deliberately NOT counted: Qwen3.5/3.6's DeltaNet blocks
#: use one for their LINEAR attention, which caches nothing per token.
_ATTN_K_RE = re.compile(r"^blk\.(\d+)\.attn_k\.")

#: Refuse a tensor table larger than any real model's. Bounds the walk on a
#: corrupt file the same way ``MAX_HEADER_BYTES`` bounds the KV section.
_MAX_TENSORS = 1_000_000


def _kv_tensor_layers(cur: _Cursor, tensor_count: int) -> list[int]:
    """Block indices that own an ``attn_k`` tensor, from the tensor infos.

    Each info record is ``name, n_dims:u32, dims:u64[n_dims], type:u32,
    offset:u64`` — the walk reads names and skips the rest.
    """
    if tensor_count > _MAX_TENSORS:
        raise ValueError("gguf tensor table implausibly large")
    layers: set[int] = set()
    for _ in range(tensor_count):
        name = cur.string()
        n_dims = struct.unpack("<I", cur.take(4))[0]
        if n_dims > 8:
            raise ValueError(f"gguf tensor {name!r} has {n_dims} dims")
        cur.skip(8 * n_dims + 4 + 8)
        m = _ATTN_K_RE.match(name)
        if m:
            layers.add(int(m.group(1)))
    return sorted(layers)


# llama.cpp sizes the sliding-window cache at the window times the number of
# sequences sharing a unified cache, plus one micro-batch
# (src/llama-kv-cache-iswa.cpp: min(ctx, n_swa * n_seq_max + n_ubatch)).
# llama-server's automatic slot count is 4 and its default ubatch is 512.
SWA_SEQS = 4
SWA_UBATCH = 512


def _per_layer(value: Any, n: int) -> Optional[list]:
    """A GGUF per-layer array as a list of length ``n``, else None."""
    if isinstance(value, (list, tuple)) and len(value) == n:
        return list(value)
    return None


def kv_layout(kv: dict) -> Optional[list[dict]]:
    """Per-layer KV-cache geometry, grouped — or None for a plain model.

    None means "every block caches the full context with the same heads",
    which is exactly what ``n_layers x n_kv_heads x head_dim`` already
    computes, so a dense model's estimate is untouched by this function.

    A list is returned when the header PROVES the model is not that:

    - **hybrid** — fewer blocks own ``attn_k`` than ``block_count`` (Qwen3.5
      DeltaNet, Qwen3-Next, Nemotron-H, Jamba), or a per-layer
      ``head_count_kv`` holds zeros; without the tensor walk,
      ``full_attention_interval`` says which blocks attend.
    - **sliding window** — ``attention.sliding_window`` plus an explicit
      per-layer ``sliding_window_pattern``: those blocks cache
      ``min(ctx, window x 4 + 512)`` tokens, not the context.
    - **per-layer heads** — a ``head_count_kv`` array whose values differ.

    Each group is ``{layers, kv_heads, k_dim, v_dim, window}``, window None
    for a full-context block. A model with an SWA window but no explicit
    pattern is left dense: which blocks slide is then unknowable from the
    header, and over-counting is the safe direction.
    """
    arch = kv.get("general.architecture")
    if not arch:
        return None

    def g(suffix: str):
        return kv.get(f"{arch}.{suffix}")

    try:
        n = int(g("block_count") or 0)
    except (TypeError, ValueError):
        return None
    if n <= 0:
        return None

    hkv_raw = g("attention.head_count_kv")
    hq_raw = g("attention.head_count")
    hkv = _per_layer(hkv_raw, n)

    def scalar(v):
        if isinstance(v, (list, tuple)):
            vals = [int(x) for x in v if x]
            return max(vals) if vals else None
        return int(v) if v else None

    hkv_s = scalar(hkv_raw) or scalar(hq_raw)
    hidden = g("embedding_length")
    k_dim = g("attention.key_length")
    if not k_dim and hidden and scalar(hq_raw):
        k_dim = int(hidden) // int(scalar(hq_raw))
    if not k_dim or not hkv_s:
        return None
    k_dim = int(k_dim)
    v_dim = int(g("attention.value_length") or k_dim)
    k_swa = int(g("attention.key_length_swa") or k_dim)
    v_swa = int(g("attention.value_length_swa") or v_dim)

    # --- which blocks carry a KV cache --------------------------------------
    kv_layers = set(range(n))
    hybrid = False
    tensor_layers = kv.get("_kv_tensor_layers")
    if tensor_layers:
        found = {int(i) for i in tensor_layers if 0 <= int(i) < n}
        if found and len(found) < n:
            kv_layers, hybrid = found, True
    elif g("full_attention_interval"):
        step = int(g("full_attention_interval"))
        nextn = int(g("nextn_predict_layers") or 0)
        main = max(0, n - nextn)
        if step > 1:
            kv_layers = ({i for i in range(main) if (i + 1) % step == 0}
                         | set(range(main, n)))
            hybrid = len(kv_layers) < n
    if hkv is not None and any(int(x or 0) == 0 for x in hkv):
        zero = {i for i, x in enumerate(hkv) if int(x or 0) == 0}
        kv_layers -= zero
        hybrid = True

    # --- which of them slide -------------------------------------------------
    window = g("attention.sliding_window")
    pattern = _per_layer(g("attention.sliding_window_pattern"), n)
    sliding = ({i for i, s in enumerate(pattern) if s}
               if window and pattern is not None else set())

    varied = hkv is not None and len({int(x) for x in hkv if x}) > 1
    if not hybrid and not sliding and not varied:
        return None

    groups: dict[tuple, int] = {}
    for i in sorted(kv_layers):
        heads = int((hkv[i] if hkv is not None else 0) or 0) or hkv_s
        if i in sliding:
            key = (heads, k_swa, v_swa, int(window))
        else:
            key = (heads, k_dim, v_dim, None)
        groups[key] = groups.get(key, 0) + 1
    return [{"layers": c, "kv_heads": h, "k_dim": kd, "v_dim": vd, "window": w}
            for (h, kd, vd, w), c in groups.items()]


def attention_dims(path: str) -> Optional[dict]:
    """``{arch, n_layers, n_kv_heads, head_dim, context_length, …}`` or None.

    ``head_dim`` follows the same derivation ``ingest.read_gguf_metadata``
    uses: the explicit ``attention.key_length`` when the architecture publishes
    it, else ``embedding_length / head_count``. A per-layer ``head_count_kv``
    list collapses to its MAXIMUM so the estimate can never under-count.

    ``kv_layout`` / ``n_kv_layers`` are set only for a model whose KV cache
    is NOT ``n_layers x n_kv_heads x head_dim`` — see :func:`kv_layout`.
    ``nextn_predict_layers`` is the count of multi-token-prediction heads.
    """
    kv = read_kv(path, tensors=True)
    if not kv:
        return None
    arch = kv.get("general.architecture")
    if not arch:
        return None

    def g(suffix: str):
        return kv.get(f"{arch}.{suffix}")

    n_kv_heads = g("attention.head_count_kv")
    if isinstance(n_kv_heads, (list, tuple)) and n_kv_heads:
        n_kv_heads = max(int(x) for x in n_kv_heads)
    n_heads = g("attention.head_count")
    if isinstance(n_heads, (list, tuple)) and n_heads:
        n_heads = max(int(x) for x in n_heads)
    hidden = g("embedding_length")
    key_len = g("attention.key_length")

    head_dim = None
    if key_len:
        head_dim = int(key_len)
    elif hidden and n_heads:
        head_dim = int(hidden) // int(n_heads)

    out = {
        "arch": arch,
        "n_layers": int(g("block_count")) if g("block_count") else None,
        "n_kv_heads": int(n_kv_heads) if n_kv_heads else None,
        "head_dim": head_dim,
        "context_length": int(g("context_length")) if g("context_length") else None,
        "expert_count": int(g("expert_count")) if g("expert_count") else None,
        "expert_used_count": (int(g("expert_used_count"))
                              if g("expert_used_count") else None),
        "name": kv.get("general.name"),
        "size_label": kv.get("general.size_label"),
        "nextn_predict_layers": (int(g("nextn_predict_layers"))
                                 if g("nextn_predict_layers") else None),
    }
    layout = kv_layout(kv)
    if layout:
        out["kv_layout"] = layout
        out["n_kv_layers"] = sum(grp["layers"] for grp in layout)
    return out


__all__ = ["GGUF_MAGIC", "MAX_HEADER_BYTES", "SWA_SEQS", "SWA_UBATCH",
           "attention_dims", "kv_layout", "read_kv"]
