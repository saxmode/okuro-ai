# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Where a pulled model file lands so the RUNTIME that runs it finds it
#          (Onboarding v2 W8). A graph runtime (ComfyUI) reads its model files
#          from its search dirs — the folder map of its extra_model_paths.yaml
#          plus its own models/ dir — so a pull for it lands in one of those or
#          is refused with the dirs named. No default bucket: an unknown kind of
#          model is never filed under `text`.
# index:
#   GRAPH_CAPABILITIES / BUNDLE_SERVED       (which runtime reads a pull)
#   class SearchDir
#   def search_dirs        (the graph runtime's folder map, read like ComfyUI reads it)
#   def kind_of            (a file path -> the ComfyUI folder it belongs in, or None)
#   def dirs_for           (search dirs of a kind, optionally inside one root)
#   def search_dir_of      (the search dir a path is at or under, for a kind)
#   def refuse_to          (None when `to` is a search dir; else the reason)
#   def writable           (can okuro create files at or under this path)
# AGENT_HEADER_END -->
"""Placement of a pulled file into a runtime's search dirs.

**Why.** A pull used to file a model by its catalog modality — ``image/``,
``video/``, ``text/`` — and an unknown modality fell to ``text``. A LoRA pulled
for a video model landed in ``video/<repo>/loras/``, a dir no ComfyUI folder
lists, so the graph could not load it; a repack whose modality the catalog
could not read went to ``text/``. The runtime decides what it can see, so the
runtime's own folder map decides where a file goes.

**The folder map** is read the way ComfyUI reads it: ``extra_model_paths.yaml``
of the ComfyUI okuro runs (``comfy_install.comfy_home``) through
``yaml.safe_load`` — a repeated key keeps its last value, exactly as ComfyUI
sees it — each ``<folder>: <subdir>`` line under a section's ``base_path``,
plus the install's own ``models/<subdir>`` for every folder its
``folder_paths.py`` declares (``comfy_install.model_folders``). ComfyUI lists
files recursively, so a path AT or UNDER a search dir is visible.

**Which pulls this governs.** Models served by a GRAPH runtime (picture,
video, 3D) and models whose kind is unknown. Models okuro serves through its
bundles (text, vision-language, speech) are read through the bundle's links
from anywhere in a model store, so their store bucket stays the rule. A model
SERVICE's files arrive through its ``service_install`` steps into the
service's own folder (``jobs.service_install``), not through this pull.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional

log = logging.getLogger("okuro.ai_models.placement")

#: Bundle capabilities a graph runtime (ComfyUI) runs.
GRAPH_CAPABILITIES = ("image", "video", "3d")
#: Capabilities okuro serves through its bundle (engine runner, voice
#: resolver): the bundle links the files wherever they are in a store.
BUNDLE_SERVED = ("llm", "vlm", "embed", "tts", "stt", "music", "audio")

#: A file's bundle role -> the ComfyUI folder it is loaded from, for a file
#: whose path names no folder. Roles come from ``acquire._role_for`` (the
#: file's own name), so this is a table of component kinds, never models.
_ROLE_FOLDER = {"text_encoder": "text_encoders", "vae": "vae", "lora": "loras",
                "clip_vision": "clip_vision", "audio_encoder": "audio_encoders"}


@dataclass(frozen=True)
class SearchDir:
    """One directory a graph runtime lists model files of ``folder`` from."""

    folder: str
    path: str
    section: str

    def to_dict(self) -> dict:
        return {"folder": self.folder, "path": self.path, "section": self.section}


def _home(home: Optional[Path]) -> Path:
    from okuro.inference.comfy_install import comfy_home

    return Path(home) if home is not None else comfy_home()


def search_dirs(home: Optional[Path] = None) -> list[SearchDir]:
    """Every (folder, dir) the graph runtime at ``home`` reads model files from.

    ``[]`` when there is no ComfyUI at ``home``. Never raises: an unreadable
    folder map is logged and read as no dirs, and a pull for a graph runtime
    then refuses with that said.
    """
    import yaml

    from okuro.inference.comfy_install import LEGACY_FOLDERS, model_folders

    home = _home(home)
    out: list[SearchDir] = []
    seen: set[tuple[str, str]] = set()

    def add(folder: str, path: str, section: str) -> None:
        folder = LEGACY_FOLDERS.get(folder, folder)
        p = os.path.normpath(os.path.expanduser(path))
        if (folder, p) not in seen:
            seen.add((folder, p))
            out.append(SearchDir(folder, p, section))

    cfg = home / "extra_model_paths.yaml"
    try:
        data = yaml.safe_load(cfg.read_text(encoding="utf-8")) if cfg.is_file() else None
    except Exception as exc:  # noqa: BLE001 — a broken map is "no dirs", said
        log.warning("unreadable %s: %s", cfg, exc)
        data = None
    for section, spec in (data or {}).items() if isinstance(data, dict) else ():
        if not isinstance(spec, dict):
            continue
        base = os.path.expanduser(str(spec.get("base_path") or "").strip())
        if base and not os.path.isabs(base):
            base = str(cfg.parent / base)
        for key, val in spec.items():
            if key in ("base_path", "is_default") or val is None:
                continue
            for line in str(val).splitlines():
                line = line.strip()
                if line:
                    add(str(key), os.path.join(base, line) if base else line, str(section))
    for folder, subs in model_folders(home).items():
        for sub in subs:
            add(folder, str(home / "models" / sub), "models_dir")
    return out


def kind_of(name: str, folders: Optional[Iterable[str]] = None) -> Optional[str]:
    """The ComfyUI folder a file belongs in, from its own path, or None.

    A folder named in the path wins (``vae/x.safetensors``,
    ``split_files/text_encoders/y.safetensors`` — a Comfy-Org repack names
    each part's folder); else the role its file name gives
    (``clip_l.safetensors`` -> text_encoders). A main weights file names no
    folder by itself (checkpoint and diffusion model look alike), so it is
    None: the caller declares the kind or the pull asks for ``to``.
    """
    from okuro.inference.comfy_install import LEGACY_FOLDERS, MODEL_KINDS

    from .acquire import _role_for

    known = set(folders or ()) | set(MODEL_KINDS) | set(LEGACY_FOLDERS)
    for part in reversed(Path(str(name or "")).parts[:-1]):
        if part in known:
            return LEGACY_FOLDERS.get(part, part)
    return _ROLE_FOLDER.get(_role_for(str(name or "")))


def _at_or_under(path: str, root: str) -> bool:
    p, r = os.path.normpath(path), os.path.normpath(root)
    return p == r or p.startswith(r.rstrip("/") + os.sep)


def dirs_for(kind: Optional[str], dirs: list[SearchDir], *,
             inside: Optional[Path] = None) -> list[SearchDir]:
    """The search dirs of ``kind`` (every kind when None), optionally only
    those at or under ``inside`` (a model store's root)."""
    out = [d for d in dirs if kind is None or d.folder == kind]
    if inside is not None:
        out = [d for d in out if _at_or_under(d.path, str(inside))]
    return out


def search_dir_of(path, kind: Optional[str], dirs: list[SearchDir]) -> Optional[SearchDir]:
    """The deepest search dir (of ``kind``, any when None) ``path`` is at or under."""
    hits = [d for d in dirs_for(kind, dirs) if _at_or_under(str(path), d.path)]
    return max(hits, key=lambda d: len(d.path)) if hits else None


def writable(path) -> bool:
    """True when okuro can write at ``path`` (its nearest existing ancestor).

    A ComfyUI library folder can be root-owned (measured 2026-10-07:
    ``comfyui/diffusion_models`` -> EACCES on a pull), so a placement never
    picks one and a ``to`` there is refused before any byte moves."""
    p = Path(str(path))
    while not p.exists() and p != p.parent:
        p = p.parent
    return p.is_dir() and os.access(p, os.W_OK | os.X_OK)


def refuse_to(path, kind: Optional[str], dirs: list[SearchDir]) -> Optional[str]:
    """None when ``path`` is at or under a search dir of ``kind``; else why not."""
    if search_dir_of(path, kind, dirs) is not None:
        return None
    if not dirs:
        return ("the graph runtime (ComfyUI) has no model folders to read from — "
                "no extra_model_paths.yaml and no models/ dir at its home")
    of_kind = dirs_for(kind, dirs)
    what = f"its {kind} folder" if kind else "any of its model folders"
    sample = ", ".join(d.path for d in of_kind[:4]) or "(none for this kind)"
    return (f"{path} is not a folder the runtime reads — ComfyUI would not list a file "
            f"there. Put it in {what}: {sample}"
            + (f" (+{len(of_kind) - 4} more)" if len(of_kind) > 4 else ""))


__all__ = ["BUNDLE_SERVED", "GRAPH_CAPABILITIES", "SearchDir", "dirs_for", "kind_of",
           "refuse_to", "search_dir_of", "search_dirs", "writable"]
