# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The ONE way okuro says a model's name to a person: NAME VERSION
#          (SIZE) — "gemma-4-12B-it-heretic-GGUF (Q4_K_M)" reads "Gemma 4
#          (12B)". Presentation only: the raw id / display_name stay the
#          identity everywhere they are stored and matched; this runs where a
#          name meets a human (pages, notifications, pickers).
# index: humanize | parse | name_of (THE name of a listed model row) | names_of (models
#        listed together: unique, told apart by what differs) | NOISE_WORDS | CASE
# AGENT_HEADER_END -->
"""Model names a person can read.

Owner, 2026-11-04: *"they are hard to read. I expect NAME VERSION SIZE: e.g.
GEMMA 4 (12B). This needs to be an okuro-wide service for humanizing model
names."* Before this module every surface spelled a model its own way — the
GPU page showed the bundle's display name, the history the raw ref, Make the
engine name — so one model had up to four spellings on one page.

The rules come from the 75 bundles on the box (2026-11-04), not from a
guess at naming schemes:

==============================  ==============================================
what is dropped                 why
==============================  ==============================================
capability prefix (``text.``)   okuro's storage key, not the model's name
quantisation / file format      ``Q4_K_M``, ``GGUF``, ``fp16``, ``.safetensors``
                                — how it is stored, not what it is
brackets, emoji, other scripts  ``(Q8_0)``, ``[NSFW checkpoint]``, ``⚜️💀``,
                                ``完美世界`` — decoration and duplicates
uploader prefixes               ``huihui-``, ``mlabonne_``, ``deepreinforce-ai_``
variant tags                    ``it``, ``Instruct``, ``abliterated``,
                                ``heretic``, ``uncensored``, ``UD``, ``qat`` —
                                and a version right after one (``-v3``,
                                ``.i1``): that is the variant's, not the model's
active / context sizes          ``A3B`` (when a total size exists), ``524k``
==============================  ==============================================

What stays, in its own order: family, version, descriptors ("Coder",
"Next", "VL", "Thinking"), then the total size in parentheses.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Optional

#: okuro's capability prefixes on a model ref (``text.qwen3-32b.q4-k-m``)
CAPABILITIES = frozenset({"text", "vision", "image", "video", "audio", "tts", "stt", "llm", "3d",
                          "unknown", "music", "embed", "embedding", "upscale", "depth", "mask"})

#: How a model is STORED or which VARIANT of it this is — never its name.
NOISE_WORDS = frozenset({
    # file formats / packaging
    "gguf", "safetensors", "ckpt", "pt", "bin", "onnx", "mlx", "awq", "gptq", "exl2",
    "comfyui", "repackaged", "checkpoint",
    # precision
    "fp16", "fp32", "fp8", "fp4", "bf16", "f16", "f32", "int8", "int4", "nf4",
    # tuning / release variants
    "it", "instruct", "inst", "chat", "abliterated", "ablit", "obliterated", "heretic",
    "uncensored", "uncen", "ud", "qat", "nsfw", "sfw", "hybrid", "pruned", "i1",
    "imatrix", "quant", "quantized", "d", "au", "dau",
    # distillation tags: a model trained on another family's output names
    # that family ("Qwen3.6 … Claude-4.7-Opus") — not this model's name
    "claude", "opus", "sonnet", "haiku", "gpt", "gemini",
})

#: Variant tags whose next version-looking token is the VARIANT's version.
_VARIANTS = frozenset({"abliterated", "ablit", "obliterated", "heretic", "uncensored", "uncen",
                       "claude", "opus", "sonnet", "haiku", "gpt", "gemini"})

#: Uploader / org prefixes (the model is theirs only as a repack).
_ORGS = frozenset({"huihui", "huihui-ai", "mlabonne", "meta", "bartowski", "unsloth", "thebloke",
                   "lmstudio-community", "deepreinforce-ai", "deepreinforce", "mradermacher",
                   "nousresearch", "cognitivecomputations"})

#: The family's own casing (looked up lower-case).
CASE = {
    "qwen": "Qwen", "gemma": "Gemma", "llama": "Llama", "mistral": "Mistral", "glm": "GLM",
    "flux": "FLUX", "ltx": "LTX", "wan": "Wan", "deepseek": "DeepSeek", "minimax": "MiniMax",
    "vl": "VL", "moe": "MoE", "tts": "TTS", "stt": "STT", "sd": "SD", "xl": "XL", "xxl": "XXL",
    "dit": "DiT", "r1": "R1", "yue": "YuE", "dmd": "DMD", "mop": "MoP",
    "moge": "MoGe", "knowline": "KnowLine", "hunyuan": "Hunyuan", "omni": "Omni",
    "i2v": "I2V", "t2v": "T2V", "s2v": "S2V", "gpt": "GPT", "ace": "ACE", "url": "URL", "sdxl": "SDXL", "sd3": "SD3",
    # runtime-only models the ability map once listed by their raw id (measured
    # 2026-11-24: image.ldm3d, image.ldm3d-pano, image.pp-doclayoutv3) and tools
    "ldm": "LDM", "pp": "PP", "doclayout": "DocLayout", "ffmpeg": "FFmpeg",
}
#: a version glued to the end of a long word ("doclayoutv3", "DocLayoutV3"): the
#: word, then the version — a family of 4+ letters, so "ltxv2" stays one word
_GLUED_VERSION = re.compile(r"(?<=[A-Za-z]{4})[vV](?=\d+(?:\.\d+)*$)")

_SIZE = r"\d+(?:\.\d+)?[bBmM]"
_TOKEN = re.compile(
    r"(?P<moe>\d+[xX]\d+(?:\.\d+)?[bB])(?![A-Za-z])"           # 8X3B
    r"|(?P<active>[aA]\d+(?:\.\d+)?[bB])(?![A-Za-z])"           # A3B
    rf"|(?P<size>{_SIZE})(?![A-Za-z])"                          # 12B · 0.6B · 350M
    r"|(?P<ctx>\d+[kK])(?![A-Za-z])"                            # 524k
    r"|(?P<dim>\d[dD])(?![A-Za-z])"                             # 3D
    r"|(?P<hex>\d+x\d+)(?![A-Za-z\d])"                          # 0x7
    r"|(?P<code>[A-Za-z]{1,2}\d+(?:\.\d+)*[A-Za-z]{0,2})(?![A-Za-z\d])"   # R1 H3 I2V v0.3 L3.2
    r"|(?P<word>[A-Za-z]+)"
    r"|(?P<num>\d+(?:\.\d+)*)"
)
_VERSION = re.compile(r"^[vV]\d+(?:\.\d+)*$")
_ID_QUANT = re.compile(r"^(?:i?q\d+(?:-[a-z0-9]+)*|b?f\d+|fp\d+|int\d+|nf\d|gguf|safetensors|ckpt|bin|pt)$")
#: a whole piece that is storage noise ("int8", "fp16", "q4", "i1")
_PIECE_NOISE = re.compile(r"^(?:i?q\d+(?:_[a-z0-9]+)*|b?f\d+|fp\d+|int\d+|nf\d|i\d)$", re.I)
_ORG_PREFIX = re.compile(r"^([A-Za-z0-9-]+)_(?=[A-Za-z])")


def _strip_id(s: str) -> str:
    """A model REF (``text.gemma-4-12b-it-heretic-gguf.q4-k-m``) -> its name
    part (``gemma-4-12b-it-heretic-gguf``)."""
    head, sep, rest = s.partition(".")
    if sep and head.lower() in CAPABILITIES and rest:
        s = rest
    parts = s.split(".")
    while len(parts) > 1 and _ID_QUANT.match(parts[-1].lower()):
        parts.pop()
    return ".".join(parts)


def _clean(raw: str) -> tuple[str, bool]:
    """``(text, slug)`` — the readable part of a raw name; ``slug``: it came
    from an id (no spaces, no dots left), so ``2-5`` was once ``2.5``."""
    s = str(raw or "").strip()
    if not s:
        return "", False
    s = s.split(" · ", 1)[0]                                     # "… · 524k, YaRN ×2"
    if " " not in s:
        s = _strip_id(s)
    s = "".join(c for c in s if c.isascii())                     # emoji, other scripts
    # a size in parentheses is OUR output ("Gemma 4 (12B)") — keep it, so a
    # name humanized twice reads the same (idempotent); every other bracket
    # is decoration: (Q4_K_M) · [NSFW checkpoint]
    s = re.sub(r"\((\d+(?:\.\d+)?[bBmM])\)", r" \1 ", s)
    s = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", s)
    s = s.split(" | ", 1)[0]
    segs = [x.strip() for x in s.split(" - ")]
    if len(segs) > 2:                                            # "Name - V9 is here - promo"
        nxt = segs[1].split()
        s = segs[0] + (f" {nxt[0]}" if nxt and _VERSION.match(nxt[0]) else "")
    else:
        s = " ".join(segs)
    if slug_in := (" " not in s and "." not in s):
        # "qwen3-0-6b" was Qwen3-0.6B (a 0.x size right after a family's
        # number) — but "ornith-1-0-9b" was Ornith-1.0-9B: the version pair
        # wins when the first number stands alone
        s = re.sub(r"(?<=[A-Za-z]\d)-0-(\d[bBmM])(?![A-Za-z\d])", r"-0.\1", s)
        s = re.sub(r"(?<![\d.])([aA]\d)-(\d[bB])(?![A-Za-z\d])", r"\1.\2", s)   # a2-5b -> a2.5b
        s = re.sub(r"(?<![\d.])(\d{1,2})-(\d)(?=-|$)", r"\1.\2", s)              # 2-5 -> 2.5
    m = _ORG_PREFIX.match(s)
    if m and (m.group(1).lower() in _ORGS or (m.group(1) == m.group(1).lower() and "-" in m.group(1))):
        s = s[m.end():]
    return s.strip(), slug_in


def _case(word: str) -> str:
    """The family's own casing when the source chose none (all lower / all
    upper); a casing the source chose (KnowLine, PornMaster, Moss) is kept,
    only its first letter raised."""
    low = word.lower()
    if low in CASE:                                             # a brand's own casing, always
        return CASE[low]
    if word.isupper() and len(word) > 4:
        return word[:1] + word[1:].lower()                      # FINAL -> Final
    return word[:1].upper() + word[1:]


def parse(raw: Optional[str]) -> dict:
    """``{"label", "size", "tags", "raw"}`` — ``label`` = NAME VERSION (SIZE),
    ``tags`` = the variant words that were dropped (abliterated, instruct …),
    for a tooltip or a filter; ``raw`` as given."""
    text, _slug = _clean(raw or "")
    words: list[str] = []
    tags: list[str] = []
    sizes: list[str] = []
    moe: list[str] = []
    active: list[str] = []
    drop_version = False
    pieces = []
    for piece in re.split(r"[-_\s/]+", text):
        pieces += _GLUED_VERSION.sub(" v", piece).split()
    for piece in pieces:
        if piece.lower() in NOISE_WORDS or _PIECE_NOISE.match(piece):
            tags.append(piece.lower())
            drop_version = drop_version or piece.lower() in _VARIANTS
            continue
        for m in _TOKEN.finditer(piece):
            kind, tok = m.lastgroup, m.group(0)
            low = tok.lower()
            if kind == "size":
                sizes.append(tok[:-1] + tok[-1].upper())
                continue
            if kind == "moe":
                moe.append(tok.replace("X", "x")[:-1] + "B")
                continue
            if kind == "active":
                active.append(tok[1:-1] + "B")
                continue
            if kind == "ctx":
                continue
            if low in NOISE_WORDS:
                tags.append(low)
                drop_version = drop_version or low in _VARIANTS
                continue
            if drop_version and (kind == "num" or _VERSION.match(tok)):
                drop_version = False
                continue
            drop_version = False
            if kind == "dim":
                words.append(tok[0] + "D")
            elif kind == "code" and _VERSION.match(tok):
                words.append("v" + tok[1:])
            elif kind in ("word", "code"):
                words.append(_case(tok) if kind == "word" else
                             tok.upper() if len(tok) <= 3 else tok[:1].upper() + tok[1:])
            else:                                               # num, hex
                if words and words[-1] in ("v", "V") and kind == "num":
                    words[-1] = f"v{tok}"                       # "V" + "23" -> v23
                    continue
                words.append(tok)
    # uploader prefix left as a first word ("Meta Llama", "Huihui Qwen", "Deepreinforce Ai")
    if len(words) > 1 and words[0].lower() in _ORGS:
        words.pop(0)
        if len(words) > 1 and words[0].lower() == "ai":
            words.pop(0)
    # glue a family to its "3D" ("Hunyuan" "3D" -> "Hunyuan3D")
    out: list[str] = []
    for w in words:
        if w == "3D" and out and out[-1].isalpha():
            out[-1] += w
        elif not out or out[-1].lower() != w.lower():
            out.append(w)
    # the TOTAL size: the largest plain one ("12B" over "A2.5B"; a name may
    # carry a MoE shape "8x3B" and its total "18.4B")
    size = (max(sizes, key=lambda x: float(x[:-1])) if sizes else
            moe[-1] if moe else active[-1] if active else None)
    label = " ".join(out) or str(raw or "").strip()
    if size:
        label = f"{label} ({size})"
    return {"label": label, "size": size, "tags": tags, "raw": raw}


@lru_cache(maxsize=4096)
def humanize(raw: Optional[str]) -> str:
    """NAME VERSION (SIZE) for any model id, file name or display name —
    ``"text.gemma-4-12b-it-heretic-gguf.q4-k-m"`` -> ``"Gemma 4 (12B)"``.
    Empty in, empty out. Never raises."""
    if not raw:
        return ""
    try:
        return parse(raw)["label"]
    except Exception:  # noqa: BLE001 — a name is never worth a failed page
        return str(raw)


#: dropped words that say how a file is PACKED, never which model it is: they
#: never tell two listed models apart (names_of)
_PACKING = frozenset({"gguf", "safetensors", "ckpt", "pt", "bin", "onnx", "mlx", "comfyui",
                      "repackaged", "checkpoint", "i1", "imatrix", "quant", "quantized",
                      "d", "au", "dau"})


def _quant(ref: str) -> list[str]:
    """The quantisation a model REF ends in (``text.qwen3-8b.q5-k-m`` -> ``["Q5_K_M"]``)."""
    parts = str(ref or "").split(".")
    out: list[str] = []
    while len(parts) > 1 and _ID_QUANT.match(parts[-1].lower()):
        q = parts.pop().lower()
        if q not in _PACKING:
            out.insert(0, q.replace("-", "_").upper())
    return out


def _marks(row: dict) -> list[str]:
    """What a listed model's name DROPPED that can tell it from another — read
    from its name AND its id (a listed name is often humanized already): its
    variant words (abliterated, heretic, instruct …) as one mark, then its
    quantisation."""
    words: list[str] = []
    for raw in (row.get("name"), row.get("id")):
        for t in parse(raw or "")["tags"] if raw else ():
            if t not in _PACKING and t not in words:
                words.append(t)
    return [*([" ".join(words)] if words else []), *_quant(row.get("id") or "")]


def _differing(lists: list[list[str]]) -> list[list[str]]:
    """Each list without what every list holds — a mark of several words loses
    the words every one holds; a mark left empty goes."""
    split = [[m.split() for m in x] for x in lists]
    common = set.intersection(*({w for m in x for w in m} for x in split)) if split else set()
    return [[" ".join(w for w in m if w not in common) for m in x
             if any(w not in common for w in m)] for x in split]


def names_of(rows) -> list[str]:
    """THE names of models LISTED TOGETHER (a Module's model chips, a picker,
    "its models that can: …"): each its :func:`name_of`; two that would read
    the same are told apart by what actually differs — the variant words and
    the quantisation the name dropped ("Qwen 2.5 (7B) · abliterated · Q5_K_M"
    / "Qwen 2.5 (7B) · Q8_0"), else the parts of their ids that differ. In the
    order of ``rows``; a name no other row shares is left as it is."""
    rows = [r or {} for r in rows or ()]
    out = [name_of(r) for r in rows]
    for how in (_marks, lambda r: [t for t in re.split(r"[._-]+", str(r.get("id") or "").lower()) if t]):
        for name in sorted({n for n in out if out.count(n) > 1}):
            idx = [i for i, n in enumerate(out) if n == name]
            for i, extra in zip(idx, _differing([how(rows[i]) for i in idx])):
                if extra:
                    out[i] = f"{name} · {(' · ' if how is _marks else '-').join(extra)}"
    return out


def name_of(row: Optional[dict]) -> str:
    """THE name a model row is shown by, wherever a row is listed: its own name
    (the engine record's display name), else its id — through :func:`humanize`,
    so no surface ever shows a raw id ("image.ldm3d" -> "LDM3D"); a name the
    person gave his OWN model (``own``, a name that is not its id) is his and
    stays as written. Empty for no row."""
    row = row or {}
    name, rid = str(row.get("name") or "").strip(), str(row.get("id") or "").strip()
    if row.get("own") and name and name != rid:
        return name            # the name he gave his own model ("myFlux"): his words, as written
    return humanize(name or rid) or rid


__all__ = ["CAPABILITIES", "CASE", "NOISE_WORDS", "humanize", "name_of", "names_of", "parse"]
