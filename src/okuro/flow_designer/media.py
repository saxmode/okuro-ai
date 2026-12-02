# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro-flow node media — the two optional node.data fields `icon`
#   (an icon-library id) and `images` (screenshots in okuro's artifact image
#   store, held by reference). Turns what an agent passes (an icon name, a
#   local file path) into what the graph stores (an id, a ref).
# index: IMAGE_ID_RE | ICON_ID_RE | MediaError | resolve_icon | ingest_images
#   | normalize_nodes
# AGENT_HEADER_END -->
"""Node icons and screenshots for okuro-flow.

THE CONTRACT (what a saved graph holds, the same over REST, MCP and the canvas)::

    node.data.icon   = "<icon-library uuid>"                 # optional
    node.data.images = [{"id": "<16-hex image id>",          # optional
                         "caption": "…"}]                    # caption optional

* ``icon`` is an id from okuro's icon library (``assets_icon_search``). The
  canvas draws it as a silhouette in the node's palette colour, so a
  multicolour icon still reads as part of the node.
* ``images`` are REFERENCES into okuro's artifact image store
  (``okuro.sense.artifact_images``), served at ``/api/artifact-images/<id>``.
  The graph never holds the bytes — no base64 in the flow JSON.

WHAT AN AGENT MAY PASS (``flow_designer_save``), resolved here before storing:

* ``icon``: the uuid, or ``"<set>/<name>"`` (``"lucide/camera"``), or a bare
  name that exists in exactly one set. Ambiguity is refused with the candidates.
* ``images[i]``: ``{id, caption?}`` (an existing ref, kept as is) or
  ``{path, source, caption?}`` (a local PNG/JPEG/GIF/WebP, ingested). Ingest
  reuses the row already holding the same bytes, so re-saving a flow — or
  passing the same file again — never duplicates an image.

okuro-flow stays a free-form visualizer: these fields are decoration only and
carry no orchestration meaning.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

IMAGE_ID_RE = re.compile(r"^[0-9a-f]{16}$")
ICON_ID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
MAX_IMAGES_PER_NODE = 12


class MediaError(ValueError):
    """Refused node media; the message names the remedy."""


# ---------------------------------------------------------------------------
# icons
# ---------------------------------------------------------------------------
def _icon_service():
    from okuro.assets.icons import service

    return service


def resolve_icon(value: Any, *, verify: bool = True) -> str | None:
    """An icon-library uuid for ``value``, or None when the field is empty.

    Accepts a uuid, ``"<set>/<name>"`` or a bare name; raises MediaError when
    the name is unknown or exists in more than one set."""
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise MediaError("data.icon must be a string: an icon id from assets_icon_search "
                         "or '<set>/<name>' such as 'lucide/camera'")
    raw = value.strip()
    if not verify:
        if not ICON_ID_RE.match(raw.lower()):
            raise MediaError(f"data.icon {raw!r} is not an icon id")
        return raw.lower()
    svc = _icon_service()
    from okuro.assets.icons.db import LibraryError

    if ICON_ID_RE.match(raw.lower()):
        try:
            found = svc.get_icon(raw.lower(), format="path")
        except LibraryError:
            return raw.lower()  # no library on this install: keep the id, it renders when one exists
        if found.get("error"):
            raise MediaError(f"data.icon {raw!r}: {found['error']} — find one with assets_icon_search")
        return raw.lower()

    set_name, _, name = raw.rpartition("/")
    kebab = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    if not kebab:
        raise MediaError(f"data.icon {raw!r} names no icon")
    try:
        res = svc.search_icons(name.replace("-", " "), limit=100,
                               set=[set_name] if set_name else None, include_svg=False)
    except LibraryError as exc:
        raise MediaError(f"data.icon {raw!r}: the icon library is not available ({exc}); "
                         "pass an icon id instead") from exc
    hits = [r for r in res.get("results") or [] if r.get("kebab_name") == kebab]
    if not hits:
        raise MediaError(f"data.icon {raw!r}: no icon named {kebab!r}"
                         + (f" in set {set_name!r}" if set_name else "")
                         + " — find one with assets_icon_search and pass its id")
    if len(hits) > 1:
        options = ", ".join(f"{'/'.join(h.get('sets') or ['?'])}/{kebab} ({h['id']})" for h in hits[:6])
        raise MediaError(f"data.icon {raw!r} exists in several sets: {options}. "
                         "Name the set ('lucide/camera') or pass the id")
    return str(hits[0]["id"])


# ---------------------------------------------------------------------------
# images
# ---------------------------------------------------------------------------
def _image_exists(image_id: str) -> bool:
    from okuro.db import get_db

    return get_db().fetchone("SELECT 1 FROM artifact_images WHERE id = ?", (image_id,)) is not None


def ingest_images(value: Any, *, node_id: str, allow_paths: bool,
                  verify: bool = True) -> list[dict] | None:
    """Normalise one node's ``images`` to ``[{id, caption?}]``.

    ``allow_paths`` lets ``{path, source}`` entries in (the MCP door: the agent
    runs on this machine). The web door holds refs only — a browser uploads its
    file first (POST /api/flow-designer/images) and saves the id it got back."""
    from okuro.sense.artifact_images import ImageError, store_image

    if value is None:
        return None
    if not isinstance(value, list):
        raise MediaError(f"node {node_id!r}: data.images must be a list of {{id, caption}} "
                         "or {path, source, caption}")
    if len(value) > MAX_IMAGES_PER_NODE:
        raise MediaError(f"node {node_id!r}: {len(value)} images; the limit is {MAX_IMAGES_PER_NODE}")
    out: list[dict] = []
    for n, spec in enumerate(value, start=1):
        where = f"node {node_id!r} images[{n}]"
        if not isinstance(spec, dict):
            raise MediaError(f"{where}: expected an object")
        caption = spec.get("caption")
        caption = str(caption).strip() if caption not in (None, "") else None
        if spec.get("id"):
            image_id = str(spec["id"]).strip()
            if not IMAGE_ID_RE.match(image_id):
                raise MediaError(f"{where}: {image_id!r} is not an image id (16 hex chars)")
            if verify and not _image_exists(image_id):
                raise MediaError(f"{where}: no image {image_id!r} in okuro's image store")
        elif spec.get("path"):
            if not allow_paths:
                raise MediaError(f"{where}: a file path is accepted over MCP only; "
                                 "upload the file and save its id")
            path = Path(str(spec["path"])).expanduser()
            try:
                data = path.read_bytes()
            except OSError as exc:
                raise MediaError(f"{where}: cannot read {path}: {exc.strerror or exc}") from exc
            try:
                row = store_image(data, source=str(spec.get("source") or ""), caption=caption,
                                  capture={"file": path.name}, reuse=True)
            except ImageError as exc:
                raise MediaError(f"{where} ({path.name}): {exc}") from exc
            image_id = row["id"]
        else:
            raise MediaError(f"{where}: needs `id` (an existing image) or `path` + `source` "
                             "(a local file to store)")
        item = {"id": image_id}
        if caption:
            item["caption"] = caption
        out.append(item)
    return out


def _normalize_data(data: dict, node_id: str, *, allow_paths: bool, verify: bool) -> dict:
    if "icon" not in data and "images" not in data:
        return data
    data = dict(data)
    if "icon" in data:
        icon = resolve_icon(data.get("icon"), verify=verify)
        if icon:
            data["icon"] = icon
        else:
            data.pop("icon", None)
    if "images" in data:
        images = ingest_images(data.get("images"), node_id=node_id, allow_paths=allow_paths,
                               verify=verify)
        if images:
            data["images"] = images
        else:
            data.pop("images", None)
    # collapsed groups carry their members inline
    if isinstance(data.get("members"), list):
        data["members"] = normalize_nodes(data["members"], allow_paths=allow_paths, verify=verify)
    return data


def normalize_nodes(nodes: list, *, allow_paths: bool = False, verify: bool = True) -> list:
    """Every node with its ``icon`` / ``images`` resolved to the stored form.
    Nodes without either field pass through untouched (same objects).

    ``verify=False`` checks SHAPE only (ids look like ids, no paths, no inline
    bytes) — the web autosave door, which runs on every keystroke and only ever
    writes ids the picker or the upload returned."""
    out = []
    for node in nodes or []:
        if not isinstance(node, dict) or not isinstance(node.get("data"), dict):
            out.append(node)
            continue
        data = node["data"]
        members = data.get("members")
        if "icon" not in data and "images" not in data and not isinstance(members, list):
            out.append(node)
            continue
        new = _normalize_data(data, str(node.get("id")), allow_paths=allow_paths, verify=verify)
        if isinstance(members, list) and new is data:
            new = dict(data)
            new["members"] = normalize_nodes(members, allow_paths=allow_paths, verify=verify)
        out.append({**node, "data": new} if new is not data else node)
    return out


__all__ = ["ICON_ID_RE", "IMAGE_ID_RE", "MAX_IMAGES_PER_NODE", "MediaError",
           "ingest_images", "normalize_nodes", "resolve_icon"]
