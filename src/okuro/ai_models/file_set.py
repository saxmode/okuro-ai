# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: A model is a SET of files. A picture/video release is often only
#          its denoiser; the text encoders and VAE it needs come from
#          elsewhere. This reads the set from the maker-side source that
#          publishes it — ComfyUI's official workflow templates, whose nodes
#          list every file with its folder and repo (comfy_template_models) —
#          and says which of those parts are already where the runtime looks
#          and how much the rest weighs. Names no model or family.
# index: PART_DIRS | line_keys | official_parts | covered | missing |
#        resident_bytes | parts_note
# AGENT_HEADER_END -->
"""Which other files a model needs to run, read from the official workflow.

Measured 2026-10-20: a Try offered "the one version there is, 7.26 GB" for a
fine-tune that ships only its denoiser; the owner's permission covered 7.3 GB,
and the run then had to ask again for the 9.35 GB text encoder and the
0.68 GB VAE its research found — the same files the official template of the
model's base lists, which okuro had stored the whole time. An earlier class
(adapters budget only the adapter, never the base's parts) is the same gap.

How a release meets its template, with no table: the template's GENERATOR
file (a file under ``diffusion_models`` / ``checkpoints`` / ``unet``) is
normalised the way the catalog normalises single files (precision words and
shard counters dropped) with every separator removed
(``qwen_image_2.1_int8_convrot`` and ``Qwen-Image-2.1`` → ``qwenimage21``;
``flux1-dev`` and ``FLUX.1-dev`` → ``flux1dev``), and it must equal the
normalised name of the release, of its repo, or of a base model it names
(``base_model``, ``base_model:<relation>:<repo>`` tags). Exact, never a
prefix: a turbo template is another model.

Which parts: only PLAIN templates count — a template that also loads a LoRA,
a model patch, a ControlNet or any other extra is a workflow variant (an
alpha-channel VAE, a reference adapter), not the model's own set. The parts
are those EVERY plain template of the generator loads (by normalised name; the
file named is the one of the template whose task is a requested mode). An
optional part one workflow adds (a prompt enhancer) drops out. No plain
template, or no part they agree on → no answer, and nothing changes.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

log = logging.getLogger("okuro.ai_models.file_set")

#: ComfyUI folders of the parts a generator cannot run without. LoRAs, model
#: patches and ControlNets in a template are extras of that workflow (a speed
#: LoRA, a guide), not parts of the model.
PART_DIRS = frozenset({"text_encoders", "clip", "clip_vision", "vae", "audio_encoders"})

#: The folders ComfyUI also reads a part's kind from under an older name.
_FOLDER_ALIASES = {"text_encoders": ("text_encoders", "clip"), "clip": ("clip", "text_encoders")}


def _key(name: str) -> str:
    from . import capabilities as C
    from . import judgement as J

    stem = str(name or "").rsplit("/", 1)[-1]
    for ext in J._WEIGHT_EXT:
        if stem.lower().endswith(ext):
            stem = stem[: -len(ext)]
            break
    return C._key(J._stem(J._SHARD_RE.sub("", stem))).replace("_", "")


def line_keys(row: dict) -> set[str]:
    """Normalised names a template's generator may carry for this release:
    its own name, its repo's name and every base model it names."""
    from . import judgement as J

    names = [str(row.get("display_name") or ""),
             str(row.get("catalog_id") or "").split(":", 1)[-1],
             str(row.get("base_model") or "")]
    for t in J._loads(row.get("source_tags"), []) or []:
        t = str(t)
        if t.lower().startswith("base_model:"):
            names.append(t.rsplit(":", 1)[-1])
    return {k for k in (_key(n.split("/")[-1]) for n in names if n) if k}


def _templates(db) -> tuple[dict[str, list[dict]], dict[str, dict]]:
    """``({template: [file rows]}, {template: index entry})`` as the feed stored them."""
    files: dict[str, list[dict]] = {}
    meta: dict[str, dict] = {}
    try:
        for r in db.fetchall("SELECT template, model_file, url, directory, repo_id "
                             "FROM comfy_template_models"):
            files.setdefault(str(r["template"]), []).append(dict(r))
    except Exception:  # noqa: BLE001 — no feed yet: no templates, no answer
        return {}, {}
    try:
        from .feeds import _loads
        from .mode_classifier import _iter_templates

        r = db.fetchone("SELECT value FROM model_feed_state WHERE key = 'comfy.index'")
        index = _loads(r["value"]) if r and r["value"] else None
        meta = {str(t.get("name")): t for t in _iter_templates(index) if t.get("name")}
    except Exception:  # noqa: BLE001 — the index only ranks; the files decide
        meta = {}
    return files, meta


def _pick(row: dict, files: dict[str, list[dict]], meta: dict[str, dict],
          modes: Iterable[str]) -> Optional[tuple[str, list[dict]]]:
    """``(template named, agreed part rows)`` or None — see the module doc."""
    from .mode_classifier import GENERATOR_DIRS, _template_local, template_tag_modes

    keys = line_keys(row)
    want = {str(m) for m in modes or []}
    plain = []
    for name, rows in files.items():
        rows = [f for f in rows if str(f.get("model_file") or "")]
        gens = [f for f in rows if str(f.get("directory") or "") in GENERATOR_DIRS]
        if not gens or not any(_key(f.get("model_file")) in keys for f in gens):
            continue
        t = meta.get(name)
        if t is not None and not _template_local(t):
            continue
        if any(str(f.get("directory") or "") not in GENERATOR_DIRS | PART_DIRS for f in rows):
            continue                    # a workflow variant: it loads an extra
        if len(gens) != 1:
            continue                    # a chain of models is a workflow, not this model
        does = {m for _tag, ids in (template_tag_modes(t) if t else []) for m in ids}
        plain.append(((not (does & want), name), name,
                      [f for f in rows if str(f.get("directory") or "") in PART_DIRS]))
    if not plain:
        return None
    plain.sort(key=lambda x: x[0])
    agreed = set.intersection(*({_key(f["model_file"]) for f in parts} for *_r, parts in plain))
    _rank, name, parts = plain[0]
    picked = [f for f in parts if _key(f["model_file"]) in agreed]
    return (name, picked) if picked else None


def _sizes(db, catalog_id: str, *, network: bool,
           fetch: Optional[Callable[[str], Any]]) -> dict[str, int]:
    """``{file name: bytes}`` of a parts repo, from its stored manifest."""
    from .try_choices import _release_files

    out: dict[str, int] = {}
    for path, size, _role in _release_files(db, catalog_id, network=network, fetch=fetch):
        if size:
            out.setdefault(path.rsplit("/", 1)[-1], int(size))
    return out


def _on_disk(name: str, folder: str, dirs) -> Optional[str]:
    """Where the runtime already sees a file of this name in this folder.
    ComfyUI's own missing-model check looks the same way: name, top level."""
    folders = _FOLDER_ALIASES.get(folder, (folder,))
    for d in dirs or []:
        if getattr(d, "folder", None) in folders:
            p = Path(str(getattr(d, "path", "") or "")) / name
            if p.is_file():
                return str(p)
    return None


def official_parts(row: dict, *, db=None, modes: Optional[Iterable[str]] = None,
                   dirs=None, network: bool = False,
                   fetch: Optional[Callable[[str], Any]] = None) -> Optional[dict]:
    """The parts the official workflow loads beside this release, or None
    when no template's generator is this release or its base.

    ``{template, files: [{path, directory, catalog_id, url, size_bytes,
    on_disk}], basis}``. ``size_bytes`` is None when the parts repo's
    manifest is not stored (and ``network`` is False); ``on_disk`` is the
    path the runtime already reads it from, else None. ``dirs`` are the
    runtime's search dirs (default: placement.search_dirs()).
    """
    if db is None:
        from okuro.db import get_db

        db = get_db()
    files, meta = _templates(db)
    if not files:
        return None
    if modes is None:
        from . import judgement as J

        modes = J._loads(row.get("modes"), []) or []
    picked = _pick(row, files, meta, modes)
    if picked is None:
        return None
    name, rows = picked
    if dirs is None:
        try:
            from . import placement as P

            dirs = P.search_dirs()
        except Exception:  # noqa: BLE001 — no runtime: nothing counts as present
            dirs = []
    parts, seen, manifests = [], set(), {}
    for f in rows:
        folder = str(f.get("directory") or "")
        fname = str(f.get("model_file") or "")
        if folder not in PART_DIRS or not fname or fname in seen:
            continue
        seen.add(fname)
        repo = str(f.get("repo_id") or "")
        cid = f"huggingface:{repo}" if repo else ""
        if cid and cid not in manifests:
            manifests[cid] = _sizes(db, cid, network=network, fetch=fetch)
        parts.append({"path": fname, "directory": folder, "catalog_id": cid,
                      "url": f.get("url"), "size_bytes": (manifests.get(cid) or {}).get(fname),
                      "on_disk": _on_disk(fname, folder, dirs)})
    if not parts:
        return None
    return {"template": name, "files": parts,
            "basis": (f"the files every plain official ComfyUI workflow of this model loads "
                      f"beside it (e.g. '{name}')")}


def covered(part: dict, own: Iterable[str]) -> bool:
    """The release's own files already fill this part: a file of that name, or
    any file in that part's folder (a repack shipping its own encoder in
    another precision is still its encoder)."""
    own = [str(p) for p in own]
    if part["path"] in {p.rsplit("/", 1)[-1] for p in own}:
        return True
    folders = set(_FOLDER_ALIASES.get(part["directory"], (part["directory"],)))
    return any(seg.lower() in folders for p in own for seg in p.split("/")[:-1])


def missing(parts: Optional[dict], own: Iterable[str] = ()) -> list[dict]:
    """The parts still to download: not where the runtime looks, not filled
    by the release's own files."""
    if not parts:
        return []
    own = list(own)
    return [p for p in parts["files"] if not p["on_disk"] and not covered(p, own)]


def resident_bytes(parts: Optional[dict], own: Iterable[str] = ()) -> int:
    """Bytes of the parts that sit in memory beside the release's own files —
    every part it does not fill itself, downloaded or already here."""
    own = list(own)
    return sum(p["size_bytes"] or 0 for p in (parts or {}).get("files") or []
               if not covered(p, own))


def parts_note(parts: Optional[dict], todo: list[dict]) -> str:
    """One line in owner words: what else it needs and what is already here."""
    if not parts:
        return ""
    from okuro.units import gb_text

    here = len(parts["files"]) - len(todo)
    known = [p["size_bytes"] for p in todo if p.get("size_bytes")]
    unknown = len(todo) - len(known)
    bits = []
    if todo:
        repos = sorted({p["catalog_id"].split(":", 1)[-1] for p in todo if p["catalog_id"]})
        size = gb_text(sum(known)) if known else "size unknown"
        bits.append(f"needs {len(todo)} more file{'s' if len(todo) != 1 else ''} to run "
                    f"({size}{f', {unknown} without a listed size' if unknown and known else ''}"
                    f"{', from ' + ', '.join(repos) if repos else ''})")
    if here:
        bits.append(f"{here} {'is' if here == 1 else 'are'} already here")
    return "; ".join(bits)


__all__ = ["PART_DIRS", "line_keys", "official_parts", "covered", "missing",
           "resident_bytes", "parts_note"]
