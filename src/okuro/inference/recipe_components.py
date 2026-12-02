# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: A comfy-graph Recipe's ``components`` (role -> model file) made
#          visible to the ComfyUI that runs it (okuro-produce R4b). Resolves
#          each role to a file on disk (the model's bundle first), links it
#          through okuro's existing seam (comfy_install.link_model into the
#          okuro section of extra_model_paths), checks ComfyUI now LISTS it,
#          and fills the graph's loader inputs with that listed name.
# index:
#   FIELD_KIND / ComponentError
#   def component_kind     (role + paths + loader targets -> models/<dir>, from ComfyUI's own folders)
#   def plan_components    (recipe -> [{role, name, src, kind, link_name, targets}])
#   def link_components    (plan -> links in <comfy home>/models/<kind>/)
#   def check_visible      (plan + graph + per-class object_info -> fail loud)
#   def fill_names         (graph + plan -> loader inputs = listed names)
#   def ensure_components  (link + check + fill: the run-time call)
# AGENT_HEADER_END -->
"""Recipe components -> files the target ComfyUI lists.

**Why.** A Recipe records the files its graph loads by role (``unet_high``,
``text_encoder``, ``vae``, ``lora_low`` …) under the names the official
template uses. Whether the ComfyUI that runs it can SEE those names was
nobody's job: the 2026-10-04 Wan 2.2 I2V check found the Comfy-Org text
encoder and VAE absent and the LoRAs listed only under ``wan/…``, so the
graph would have failed at load, minutes into a GPU lease.

**How.** No hand edit of ``extra_model_paths.yaml``: every okuro ComfyUI
already maps ``<home>/models/<kind>/`` (the ``okuro:`` section
:func:`okuro.inference.comfy_install.wire_model_paths` writes). A component
is symlinked there by :func:`~okuro.inference.comfy_install.link_model` under
its own file name, which is then the name ComfyUI lists (no subfolder).
Resolution order per role: the model bundle's file with that ROLE, then the
bundle's file with that NAME, then the component value itself when it is a
path that exists. A role that resolves to nothing fails loud before submit,
naming the role and where it was looked for.

**Which model dir.** Not a closed okuro list: the folder set is the
INSTALLED ComfyUI's own (``folder_paths.folder_names_and_paths``, read from
its source by :func:`okuro.inference.comfy_install.model_folders`), so a
category a ComfyUI release adds (``geometry_estimation`` for MoGe,
``frame_interpolation``, ``detection`` …) works without an okuro change.
Order: a known loader field (:data:`FIELD_KIND` — where okuro's names differ
from the folder's), then the role when it IS a ComfyUI folder, then a folder
in the component's own path (``geometry_estimation/x.safetensors``), then the
okuro role-prefix aliases (``unet_high`` -> ``diffusion_models``). A loader
input matches a component by file name whatever its field is called
(``LoadMoGeModel.model_name``) — the object_info listing check after linking
is the proof that the folder was right.
"""

from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Callable, Optional

#: Loader input field -> the ComfyUI model dir kind it lists from.
FIELD_KIND = {
    "unet_name": "diffusion_models",
    "clip_name": "text_encoders",
    "clip_name1": "text_encoders",
    "clip_name2": "text_encoders",
    "clip_name3": "text_encoders",
    "clip_name4": "text_encoders",
    "vae_name": "vae",
    "lora_name": "loras",
    "ckpt_name": "checkpoints",
    "control_net_name": "controlnet",
}
#: Loader classes whose ``clip_name`` is NOT a text encoder.
_CLASS_KIND = {"CLIPVisionLoader": "clip_vision", "UpscaleModelLoader": "upscale_models"}
#: Role-name prefix -> kind, for a component no loader of the graph names.
_ROLE_KIND = (("unet", "diffusion_models"), ("diffusion", "diffusion_models"),
              ("transformer", "diffusion_models"), ("text_encoder", "text_encoders"),
              ("clip_vision", "clip_vision"), ("clip", "text_encoders"),
              ("vae", "vae"), ("lora", "loras"), ("checkpoint", "checkpoints"),
              ("controlnet", "controlnet"), ("upscale", "upscale_models"))


class ComponentError(RuntimeError):
    """A Recipe component cannot be made visible to ComfyUI (missing file, or
    linked but not listed). Raised before the graph is submitted."""


def _kind_for(class_type: str, field: str) -> Optional[str]:
    if class_type in _CLASS_KIND:
        return _CLASS_KIND[class_type]
    if field == "model_name" and class_type == "UpscaleModelLoader":
        return "upscale_models"
    return FIELD_KIND.get(field)


def _loader_targets(graph: dict, basename: str) -> list[list[str]]:
    """[node_id, field, class_type] for every node input naming ``basename``
    (by file name, so a template's ``wan/x.safetensors`` matches ``x``). Any
    field: a loader's input may be called ``model_name`` (LoadMoGeModel),
    ``unet_name``, ``model`` … — the component's file name is the key."""
    out = []
    if not basename:
        return out
    for nid, node in sorted((graph or {}).items()):
        ct = str((node or {}).get("class_type") or "")
        for field, val in ((node or {}).get("inputs") or {}).items():
            if isinstance(val, str) and Path(val).name == basename:
                out.append([nid, field, ct])
    return out


def component_kind(role: str, paths: list, targets: list,
                   folders: Callable[[], dict]) -> Optional[str]:
    """The ``models/<dir>`` a component is linked into, or None. ``folders()``
    returns the installed ComfyUI's model folders (called only when the
    explicit loader table does not decide)."""
    from okuro.inference.comfy_install import folder_dir, folder_for

    for _nid, field, ct in targets:
        k = _kind_for(ct, field)
        if k:
            return k
    fs = folders() or {}
    if fs:
        f = folder_for(role, fs)
        for p in paths:
            if f:
                break
            for part in reversed(Path(str(p or "")).parts[:-1]):
                f = folder_for(part, fs)
                if f:
                    break
        if f:
            return folder_dir(f, fs)
    return next((k for p, k in _ROLE_KIND if role.lower().startswith(p)), None)


def _items(value) -> list[dict]:
    """A component value: a name/path string, a {name, path} dict, or a list."""
    vals = value if isinstance(value, list) else [value]
    out = []
    for v in vals:
        if isinstance(v, dict):
            out.append({"name": v.get("name") or Path(str(v.get("path") or "")).name,
                        "path": v.get("path")})
        elif v:
            out.append({"name": str(v), "path": str(v)})
    return out


def _load_bundle(model_ref: Optional[str], bundles_root: Optional[Path]):
    if not model_ref:
        return None, None
    from okuro.ai_models.bundle import bundles_root as _broot, load_bundle

    base = Path(bundles_root) if bundles_root is not None else _broot()
    return load_bundle(base / model_ref), base / model_ref


def plan_components(recipe: dict, *, bundles_root: Optional[Path] = None,
                    home: Optional[Path] = None) -> list[dict]:
    """Every component of a Recipe resolved to a file on disk, its ComfyUI
    dir kind and the graph inputs that load it. ``[]`` when the Recipe
    records none. Raises :class:`ComponentError` naming EVERY role that
    resolves to no existing file (role + where it was looked for). ``home``
    is the ComfyUI install whose model folders decide the dir (default
    :func:`okuro.inference.comfy_install.comfy_home`)."""
    comps = (recipe or {}).get("components") or {}
    if not comps:
        return []
    _folders: list = []

    def folders() -> dict:
        if not _folders:
            from okuro.inference.comfy_install import model_folders

            _folders.append(model_folders(home))
        return _folders[0]

    graph = recipe.get("graph") or {}
    bundle, bundle_dir = _load_bundle(recipe.get("model_ref"), bundles_root)
    files = list(getattr(bundle, "files", None) or [])
    files_dir = Path(bundle.path) / "files" if bundle is not None else None
    plan, missing, nofolder = [], [], []
    for role, value in comps.items():
        items = _items(value)
        by_role = [f for f in files if f.role == role]
        for item in items:
            declared = item["name"]
            basename = Path(declared).name
            src: Optional[Path] = None
            hit = None
            looked: list[str] = []
            if files_dir is not None:
                hit = by_role[0] if (len(items) == 1 and len(by_role) == 1) else None
                hit = hit or next((f for f in files if Path(f.name).name == basename), None)
                if hit is not None:
                    src = files_dir / hit.name
                looked.append(f"bundle {bundle_dir} (role {role!r} or file {basename!r})")
            else:
                looked.append(f"no bundle {bundle_dir}" if bundle_dir else "no model_ref")
            raw = item.get("path")
            if src is None and raw:
                cand = Path(os.path.expanduser(os.path.expandvars(str(raw))))
                if cand.is_absolute():
                    src = cand
                    looked.append(str(cand))
            if src is None or not src.exists():
                where = f"{src} (missing or dangling)" if src is not None else "; ".join(looked)
                missing.append(f"{role}: {basename} — {where}")
                continue
            targets = _loader_targets(graph, basename)
            kind = component_kind(role, [declared, hit.name if hit is not None else None],
                                  targets, folders)
            if kind is None:
                known = len(folders())
                nofolder.append(
                    f"{role}: {basename} — no known loader field names it, and neither the "
                    f"role nor its path is one of the {known} model folders of the "
                    f"installed ComfyUI" + ("" if known else " (no ComfyUI source found)"))
                continue
            plan.append({"role": role, "name": declared, "src": str(src), "kind": kind,
                         "link_name": Path(src).name, "targets": targets})
    msgs = []
    if missing:
        msgs.append("recipe components not on disk — " + " | ".join(missing))
    if nofolder:
        msgs.append("recipe components have no ComfyUI model folder — " + " | ".join(nofolder))
    if msgs:
        raise ComponentError(" ; ".join(msgs))
    return plan


def link_components(plan: list[dict], *, home: Optional[Path] = None,
                    link: Optional[Callable] = None) -> list[str]:
    """Symlink each component into ``<home>/models/<kind>/<link_name>``
    (okuro's existing seam; idempotent). Returns the link paths."""
    if link is None:
        from okuro.inference.comfy_install import link_model as link
    out = []
    for c in plan:
        out.append(str(link(Path(c["src"]), "", home=home, kind=c["kind"],
                            name=c["link_name"])))
    return out


def _options(node_info: Optional[dict], field: str) -> Optional[list]:
    """The names a loader input offers in an object_info node entry: legacy
    ``[[names…], {…}]`` or v0.3x+ ``["COMBO", {"options": [names…]}]``."""
    inputs = (node_info or {}).get("input") or {}
    for group in ("required", "optional"):
        spec = (inputs.get(group) or {}).get(field)
        if not spec:
            continue
        head = spec[0] if isinstance(spec, (list, tuple)) else None
        if isinstance(head, list):
            return head
        if head == "COMBO" and len(spec) > 1 and isinstance(spec[1], dict):
            return list(spec[1].get("options") or [])
    return None


def check_visible(graph: dict, plan: list[dict],
                  node_info: Callable[[str], Optional[dict]]) -> None:
    """Fail loud unless ComfyUI lists every component name a node of
    ``graph`` will load (a bypassed loader is not checked). ``node_info(cls)``
    returns that class's object_info entry."""
    cache: dict[str, Optional[dict]] = {}
    bad = []
    for c in plan:
        for nid, field, ct in c["targets"]:
            if nid not in graph:
                continue
            if ct not in cache:
                cache[ct] = node_info(ct)
            if cache[ct] is None:
                bad.append(f"{c['role']}: ComfyUI has no node {ct}")
                continue
            opts = _options(cache[ct], field)
            if opts is None or c["link_name"] not in opts:
                bad.append(f"{c['role']}: {ct}.{field} does not list {c['link_name']!r} "
                           f"(linked into models/{c['kind']}/ from {c['src']})")
    if bad:
        raise ComponentError("recipe components not visible to ComfyUI — " + " | ".join(bad))


def fill_names(graph: dict, plan: list[dict]) -> dict:
    """``graph`` with every component loader input set to its listed name."""
    g = copy.deepcopy(graph)
    for c in plan:
        for nid, field, _ct in c["targets"]:
            if nid in g:
                g[nid].setdefault("inputs", {})[field] = c["link_name"]
    return g


def ensure_components(graph: dict, plan: list[dict], *,
                      node_info: Callable[[str], Optional[dict]],
                      home: Optional[Path] = None, link: Optional[Callable] = None) -> dict:
    """Link, verify, fill — the call a Recipe run makes before submit."""
    if not plan:
        return graph
    link_components(plan, home=home, link=link)
    check_visible(graph, plan, node_info)
    return fill_names(graph, plan)


__all__ = ["FIELD_KIND", "ComponentError", "plan_components", "link_components",
           "check_visible", "fill_names", "ensure_components"]
