# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Provision okuro's OWN coupled ComfyUI — a shipped side-service, NOT a
#          reused foreign instance. okuro installs a pinned ComfyUI into an
#          okuro-owned home (its own venv), wires its model dirs to okuro's
#          bundle store, and hands the launch path a known home. GPL-safe: this
#          CLONES an upstream ComfyUI as a separate process at install time with
#          the user's explicit consent — okuro still never imports/forks/vendors
#          it. Edition-gated (advanced/pro) + consent-gated (never install GPL
#          software or download without asking).
# index:
#   errors / MODEL_KINDS / CAP_TO_KIND
#   def comfy_home / venv_python / is_installed / status
#   def model_folders / folder_names / folder_for / folder_dir / wired_kinds  (ComfyUI's OWN model folders, read from its source)
#   def wire_model_paths / link_model      (bundle-store <-> ComfyUI model dirs)
#   def rebase_model_paths / models_root_section  (shared model libraries)
#   def install                            (consented, edition-gated provisioner)
#   def write_lock / read_lock             (what an install really is: commits, torch)
# AGENT_HEADER_END -->
"""Provision okuro's coupled ComfyUI side-service.

The product contract (per the owner 2026-07-04): okuro SHIPS ComfyUI as a coupled
headless service — the user consents at install, okuro owns the instance and its
lifecycle (launched + broker-leased by ``inference.comfy``), and it reads okuro's
model store. okuro must never depend on a foreign ComfyUI. This module is the
install half; :mod:`okuro.inference.comfy` is the run half.

Install is idempotent and fully injectable (the subprocess runner is a param) so
the sequence is unit-testable without cloning a repo or building a venv.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Callable, Optional
from okuro.db.engine import okuro_home

COMFY_REPO = "https://github.com/comfyanonymous/ComfyUI"
# Pinned for reproducibility (SYS-VALIDATE); override via OKURO_COMFYUI_REF.
# v0.38.2 is the latest ComfyUI release tag as of 2026-10-02 (verified via
# `git ls-remote --tags`; v0.9.2 before). Bump deliberately, never float on master.
DEFAULT_REF = os.environ.get("OKURO_COMFYUI_REF", "v0.38.2")
#: Written into every install: the commits and torch it really has.
LOCK_FILE = "okuro-install.json"
#: pip constraints that keep custom-node requirements from replacing torch.
CONSTRAINTS_FILE = "constraints.txt"
_TORCH_PKGS = ("torch", "torchvision", "torchaudio")

# Runtime imports ComfyUI needs but has historically OMITTED from its
# requirements.txt (verified missing on v0.9.2 — server.py → frontend_management
# imports `requests` with no pin). Installed after requirements so a fresh okuro
# ComfyUI actually boots. Additive-only; keep minimal (DP09).
RUNTIME_EXTRAS = ("requests",)

# ComfyUI model-dir kinds okuro always wires — the floor; :func:`model_folders`
# adds every other model folder the installed ComfyUI declares.
MODEL_KINDS = (
    "checkpoints", "loras", "vae", "text_encoders", "diffusion_models",
    "controlnet", "clip_vision", "upscale_models", "embeddings",
)
# okuro bundle capability -> the ComfyUI model dir its main weight belongs in.
CAP_TO_KIND = {
    "image": "checkpoints",
    "video": "diffusion_models",
    "vae": "vae",
    "controlnet": "controlnet",
    "upscale": "upscale_models",
}


class ComfyInstallError(RuntimeError):
    """Install failed."""


class ComfyConsentRequired(ComfyInstallError):
    """The user has not consented to installing ComfyUI (GPL, external clone)."""


class ComfyEditionError(ComfyInstallError):
    """local inference is off for this edition (air)."""


def comfy_home() -> Path:
    """okuro-owned ComfyUI home: ``OKURO_COMFYUI_HOME`` → ``conventions.comfyui.home``
    (the install the runtime instances run) → ``~/.okuro/comfyui``."""
    env = os.environ.get("OKURO_COMFYUI_HOME", "").strip()
    if env:
        return Path(env)
    try:
        from okuro.inference.gpu_governor import _conv

        cfg = _conv("comfyui.home", None)
    except Exception:  # noqa: BLE001 — unreadable config = the default home
        cfg = None
    if cfg:
        return Path(os.path.expanduser(str(cfg)))
    return okuro_home() / "comfyui"


def venv_python(home: Optional[Path] = None) -> Path:
    home = home or comfy_home()
    return home / "venv" / "bin" / "python"


def is_installed(home: Optional[Path] = None) -> bool:
    """True when okuro's own ComfyUI is present + has its venv."""
    home = home or comfy_home()
    return (home / "main.py").exists() and venv_python(home).exists()


def model_root(home: Optional[Path] = None) -> Path:
    return (home or comfy_home()) / "models"


#: ComfyUI's own legacy folder aliases (folder_paths.map_legacy).
LEGACY_FOLDERS = {"unet": "diffusion_models", "clip": "text_encoders"}

_FOLDERS_CACHE: dict = {}


def _core_model_folders(text: str) -> dict:
    """``folder_names_and_paths["X"] = ([os.path.join(models_dir, "y"), …], …)``
    assignments of ComfyUI's ``folder_paths.py`` → ``{"X": ["y", …]}``. Only
    folders that live under ``models_dir`` (not configs/custom_nodes/…)."""
    import ast

    out: dict = {}
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return out
    for node in tree.body:
        if not (isinstance(node, ast.Assign) and len(node.targets) == 1):
            continue
        t = node.targets[0]
        if not (isinstance(t, ast.Subscript) and isinstance(t.value, ast.Name)
                and t.value.id == "folder_names_and_paths"
                and isinstance(t.slice, ast.Constant) and isinstance(t.slice.value, str)):
            continue
        paths = node.value.elts[0] if isinstance(node.value, ast.Tuple) and node.value.elts else None
        subs = []
        for call in getattr(paths, "elts", None) or []:
            args = getattr(call, "args", None) or []
            if (len(args) == 2 and isinstance(args[0], ast.Name) and args[0].id == "models_dir"
                    and isinstance(args[1], ast.Constant) and isinstance(args[1].value, str)):
                subs.append(args[1].value)
        if subs:
            out[t.slice.value] = subs
    return out


_CUSTOM_FOLDER = None


def _custom_model_folders(custom_nodes: Path) -> dict:
    """``add_model_folder_path("x", os.path.join(folder_paths.models_dir, "y"))``
    in the installed custom-node packs → ``{"x": ["y"]}`` (ComfyUI only learns
    these at import, so the source is the one place to read them)."""
    import re

    global _CUSTOM_FOLDER
    if _CUSTOM_FOLDER is None:
        _CUSTOM_FOLDER = re.compile(
            r"add_model_folder_path\(\s*[\"']([\w.-]+)[\"']\s*,\s*os\.path\.join\(\s*"
            r"(?:folder_paths\.)?models_dir\s*,\s*[\"']([\w.-]+)[\"']\s*\)")
    out: dict = {}
    try:
        packs = sorted(p for p in custom_nodes.iterdir() if p.is_dir())
    except OSError:
        return out
    for pack in packs:
        for py in sorted(pack.rglob("*.py")):
            try:
                text = py.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if "add_model_folder_path" not in text:
                continue
            for name, sub in _CUSTOM_FOLDER.findall(text):
                out.setdefault(LEGACY_FOLDERS.get(name, name), [])
                if sub not in out[LEGACY_FOLDERS.get(name, name)]:
                    out[LEGACY_FOLDERS.get(name, name)].append(sub)
    return out


def model_folders(home: Optional[Path] = None) -> dict:
    """Every MODEL folder the installed ComfyUI knows, read from ITS source —
    ``{folder: [subdir under models/, …]}`` (``geometry_estimation``,
    ``upscale_models``, ``diffusion_models: [unet, diffusion_models]`` …).

    Read statically (``folder_paths.py`` + custom-node packs), never by
    importing ComfyUI: okuro does not import it, and the set must be known
    before an instance runs (a Recipe's components are planned pre-lease).
    A new ComfyUI release that adds a model category is picked up without an
    okuro change. ``{}`` when there is no install at ``home``. Cached per
    ``folder_paths.py`` mtime."""
    home = Path(home) if home is not None else comfy_home()
    src = home / "folder_paths.py"
    try:
        mtime = src.stat().st_mtime
    except OSError:
        return {}
    cn = home / "custom_nodes"
    try:
        cn_mtime = cn.stat().st_mtime
    except OSError:
        cn_mtime = None
    key = (str(home), mtime, cn_mtime)
    hit = _FOLDERS_CACHE.get(str(home))
    if hit is not None and hit[0] == key:
        return {k: list(v) for k, v in hit[1].items()}
    folders = _core_model_folders(src.read_text(encoding="utf-8", errors="ignore"))
    for name, subs in _custom_model_folders(cn).items():
        cur = folders.setdefault(name, [])
        cur += [s for s in subs if s not in cur]
    _FOLDERS_CACHE[str(home)] = (key, folders)
    return {k: list(v) for k, v in folders.items()}


def folder_names(home: Optional[Path] = None) -> frozenset:
    """Every NAME a ComfyUI model folder goes by on disk: each folder of
    :func:`model_folders`, each of its subdirs under ``models/``, the legacy
    aliases and the :data:`MODEL_KINDS` floor. The one accessor for "is this
    directory name a ComfyUI model bucket" (store scan, consumer refs) — so a
    category a new ComfyUI release adds is known without an okuro change."""
    names = set(MODEL_KINDS) | set(LEGACY_FOLDERS)
    for folder, subs in model_folders(home).items():
        names.add(folder)
        names.update(subs)
    return frozenset(names)


def folder_dir(folder: str, folders: dict) -> str:
    """The subdir of ``models/`` a file of ``folder`` is linked into: the
    folder's own name when ComfyUI lists that subdir, else its first one."""
    subs = folders.get(folder) or []
    return folder if (folder in subs or not subs) else subs[0]


def wired_kinds(home: Optional[Path] = None) -> dict:
    """``{folder: subdir}`` okuro wires: :data:`MODEL_KINDS` plus every model
    folder the installed ComfyUI declares (:func:`model_folders`)."""
    folders = model_folders(home)
    out = {k: k for k in MODEL_KINDS}
    for f in sorted(folders):
        out.setdefault(f, folder_dir(f, folders))
    return out


def folder_for(name: str, folders: dict) -> Optional[str]:
    """``name`` as a ComfyUI model folder of ``folders`` (legacy aliases
    ``unet``/``clip`` and a folder's own subdir names resolve too), or None."""
    if not name:
        return None
    n = LEGACY_FOLDERS.get(name, name)
    if n in folders:
        return n
    for folder, subs in folders.items():
        if name in subs:
            return folder
    return None


def status(home: Optional[Path] = None) -> dict:
    home = home or comfy_home()
    return {
        "home": str(home),
        "installed": is_installed(home),
        "venv_python": str(venv_python(home)),
        "model_paths_config": str(home / "extra_model_paths.yaml"),
        "model_paths_wired": (home / "extra_model_paths.yaml").exists(),
        "ref": read_lock(home).get("ref") or DEFAULT_REF,
    }


def wire_model_paths(home: Optional[Path] = None,
                     *, bundles_root: Optional[Path] = None,
                     models_roots: tuple = (), extra_yaml: str = "") -> Path:
    """Create the ComfyUI model dirs + an extra_model_paths.yaml pointing at them.

    Weight files are linked into ``<home>/models/<kind>/`` from okuro's bundle
    store (see :func:`link_model`), so ComfyUI sees the models okuro manages.
    ``models_roots`` adds existing ComfyUI-style model libraries on this
    machine (each subdir = one model kind, see :func:`models_root_section`);
    ``extra_yaml`` appends further sections verbatim (e.g. another install's
    file through :func:`rebase_model_paths`). Read-only use: nothing is
    written into those libraries.
    """
    home = home or comfy_home()
    mroot = model_root(home)
    kinds = wired_kinds(home)
    for sub in kinds.values():
        (mroot / sub).mkdir(parents=True, exist_ok=True)
    lines = ["okuro:", f"    base_path: {mroot}/"]
    for kind, sub in kinds.items():
        lines.append(f"    {kind}: {sub}")
    # ComfyUI expects a `clip` key; map it to text_encoders (same dir).
    lines.append("    clip: text_encoders")
    for i, root in enumerate(models_roots):
        sec = models_root_section(Path(root), name=f"library{i + 1}")
        if sec:
            lines += ["", sec.rstrip("\n")]
    if extra_yaml.strip():
        lines += ["", extra_yaml.rstrip("\n")]
    cfg = home / "extra_model_paths.yaml"
    cfg.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return cfg


def models_root_section(root: Path, *, name: str) -> str:
    """An extra_model_paths section exposing a ComfyUI-style ``models`` dir:
    each subdirectory is the model kind of the same name (``text_encoders``
    also as ``clip``). Empty string when the root has no subdirectory."""
    try:
        kinds = sorted(p.name for p in Path(root).iterdir()
                       if p.is_dir() and not p.name.startswith("."))
    except OSError:
        return ""
    if not kinds:
        return ""
    lines = [f"{name}:", f"    base_path: {root}"]
    lines += [f"    {k}: {k}" for k in kinds]
    if "text_encoders" in kinds and "clip" not in kinds:
        lines.append("    clip: text_encoders")
    return "\n".join(lines) + "\n"


def rebase_model_paths(text: str, mapping: dict) -> str:
    """Another install's extra_model_paths.yaml with its path prefixes moved
    (``{"/models": "/srv/models"}`` turns a container's mount point back
    into the host path). Text-level on ``base_path`` lines only, so the file
    keeps its exact meaning — including repeated keys, which a YAML round
    trip would collapse."""
    out = []
    for line in text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("base_path:"):
            indent = line[: len(line) - len(stripped)]
            val = stripped.split(":", 1)[1].strip()
            for old, new in sorted(mapping.items(), key=lambda kv: -len(kv[0])):
                old = str(old).rstrip("/")
                if val == old or val.startswith(old + "/"):
                    val = str(new).rstrip("/") + val[len(old):]
                    break
            line = f"{indent}base_path: {val}"
        out.append(line)
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


def link_model(src: Path, capability: str, *, home: Optional[Path] = None,
               kind: Optional[str] = None, name: Optional[str] = None) -> Path:
    """Symlink a bundle weight into okuro's ComfyUI model dir (acquire's seam).

    ``kind`` overrides the capability→dir mapping; ``name`` the link's file
    name (default: the source's — which collides for diffusers-style parts that
    are all called ``diffusion_pytorch_model.safetensors``). Returns the link
    path. Idempotent: an existing correct link is left as-is.
    """
    home = home or comfy_home()
    dst_kind = kind or CAP_TO_KIND.get(capability, "checkpoints")
    dst_dir = model_root(home) / dst_kind
    dst_dir.mkdir(parents=True, exist_ok=True)
    link = dst_dir / (name or Path(src).name)
    if link.is_symlink() or link.exists():
        if link.is_symlink() and Path(os.readlink(link)) == Path(src):
            return link
        link.unlink()
    link.symlink_to(src)
    return link


def _default_run(argv: list[str]) -> None:
    subprocess.run(argv, check=True)


def _capture(argv: list[str]) -> str:
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=120).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def write_constraints(home: Path, *, capture: Callable[[list[str]], str] = _capture) -> Optional[Path]:
    """Pin the venv's installed torch packages into ``constraints.txt`` so a
    custom node's ``requirements.txt`` can never swap torch for another build
    (comfy_nodes passes it as ``-c``). None when nothing is installed yet."""
    out = capture([str(venv_python(home)), "-m", "pip", "list", "--format=freeze"])
    pins = [ln for ln in out.splitlines()
            if ln.split("==", 1)[0].strip().lower() in _TORCH_PKGS]
    if not pins:
        return None
    path = home / CONSTRAINTS_FILE
    path.write_text("\n".join(sorted(pins)) + "\n", encoding="utf-8")
    return path


def write_lock(home: Path, *, packs: Optional[list] = None,
               capture: Callable[[list[str]], str] = _capture) -> dict:
    """Record what this install really is (``okuro-install.json``): ComfyUI
    tag + commit, torch, every custom-node pack at its commit."""
    import json
    import time

    lock = {
        "ref": capture(["git", "-C", str(home), "describe", "--tags", "--always"]),
        "commit": capture(["git", "-C", str(home), "rev-parse", "HEAD"]),
        "torch": capture([str(venv_python(home)), "-c",
                          "import torch; print(torch.__version__)"]),
        "packs": packs if packs is not None else read_lock(home).get("packs", []),
        "written_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    (home / LOCK_FILE).write_text(json.dumps(lock, indent=2) + "\n", encoding="utf-8")
    return lock


def read_lock(home: Optional[Path] = None) -> dict:
    import json

    try:
        return json.loads(((home or comfy_home()) / LOCK_FILE).read_text())
    except (OSError, ValueError):
        return {}


def install(
    *,
    consent: bool,
    home: Optional[Path] = None,
    ref: str = DEFAULT_REF,
    detection: Optional[dict] = None,
    run: Optional[Callable[[list[str]], None]] = None,
    bundles_root: Optional[Path] = None,
    models_roots: tuple = (),
    extra_yaml: str = "",
) -> dict:
    """Provision okuro's coupled ComfyUI. Idempotent; returns :func:`status`.

    Gates: ``consent`` must be True (the user agreed to install ComfyUI — GPL,
    cloned as a separate process), and the edition must not be air. Steps: clone
    the pinned ComfyUI into ``home`` → create its venv → install torch + its
    requirements → wire the model dirs to okuro's bundle store (plus any
    shared ``models_roots`` / ``extra_yaml`` sections, see
    :func:`wire_model_paths`).
    """
    home = home or comfy_home()
    runner = run or _default_run

    if not consent:
        raise ComfyConsentRequired(
            "installing ComfyUI needs explicit consent (it clones GPL-3.0 ComfyUI "
            "as a separate side-service). Re-run with consent=True.")
    from okuro.ai_models.edition import detect_edition, local_inference_enabled
    det = detection if detection is not None else _detect()
    if not local_inference_enabled(det):
        raise ComfyEditionError(
            f"local inference is off on okuro-{detect_edition(det)}; ComfyUI is not installed here")

    if not (home / "main.py").exists():
        home.parent.mkdir(parents=True, exist_ok=True)
        runner(["git", "clone", COMFY_REPO, str(home)])
        if ref and ref != "master":
            runner(["git", "-C", str(home), "checkout", ref])
    if not venv_python(home).exists():
        runner([sys.executable, "-m", "venv", str(home / "venv")])
        vpy = str(venv_python(home))
        runner([vpy, "-m", "pip", "install", "--upgrade", "pip"])
        runner([vpy, "-m", "pip", "install", "torch", "torchvision", "torchaudio"])
        cons = write_constraints(home)
        pin = ["-c", str(cons)] if cons else []
        req = home / "requirements.txt"
        if req.exists():
            runner([vpy, "-m", "pip", "install", "-r", str(req), *pin])
        if RUNTIME_EXTRAS:
            runner([vpy, "-m", "pip", "install", *RUNTIME_EXTRAS])
    wire_model_paths(home, bundles_root=bundles_root, models_roots=models_roots,
                     extra_yaml=extra_yaml)
    return status(home)


def _detect() -> dict:
    from okuro.capability import capabilities
    return capabilities()
