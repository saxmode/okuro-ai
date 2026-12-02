# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Where the review aid READS from — the seam that keeps it generic
#          and testable. A port answers four questions: the Made item of an
#          asset id (kind, picture_kind, wall_s, made_from, url), a local
#          file holding its bytes, the Recipe version (module, settings,
#          weaknesses) and the Module (output type, quality_checks, judge).
#          LocalPort = this process's store (the test_batch unit, the API's
#          job watcher). HttpPort = a running okuro over its HTTP API —
#          READ-ONLY GETs, files cached in a working dir. Tests pass fakes.
# index: class LocalPort | class HttpPort
# AGENT_HEADER_END -->
"""Read seams for the review aid."""

from __future__ import annotations

import json
import urllib.request
from pathlib import Path
from typing import Optional


class LocalPort:
    """This process's asset store and Recipe tables."""

    def item(self, asset_id: str) -> Optional[dict]:
        from okuro.media import made

        return made.get_made(asset_id)

    def file(self, asset_id: str) -> Optional[Path]:
        from okuro.assets import store

        row = store.get_asset(asset_id)
        return store.resolve_file(row) if row else None

    def recipe(self, recipe_id: str, version: int) -> Optional[dict]:
        from okuro.ai_models import recipes as R

        return R.get(recipe_id, version)

    def module(self, module_id: str) -> Optional[dict]:
        from okuro.ai_models import recipes as R

        return R.get_module(module_id)


class HttpPort:
    """A running okuro, over GETs only (``Authorization: Bearer <token>``)."""

    def __init__(self, base: str, token: str, cache_dir: Path):
        self.base = base.rstrip("/")
        self.token = token
        self.cache = Path(cache_dir)
        self.cache.mkdir(parents=True, exist_ok=True)
        self._recipes: dict[str, list[dict]] = {}

    def _get(self, path: str) -> bytes:
        req = urllib.request.Request(self.base + path,
                                     headers={"Authorization": f"Bearer {self.token}"})
        with urllib.request.urlopen(req, timeout=60) as r:  # noqa: S310 — local API
            return r.read()

    def _json(self, path: str):
        try:
            return json.loads(self._get(path))
        except Exception:  # noqa: BLE001 — a missing row reads as None
            return None

    def item(self, asset_id: str) -> Optional[dict]:
        return self._json(f"/api/made/{asset_id}")

    def file(self, asset_id: str) -> Optional[Path]:
        it = self.item(asset_id) or {}
        url = it.get("url") or f"/api/assets/media/{asset_id}/file"
        ext = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp",
               "video/mp4": ".mp4", "video/webm": ".webm", "audio/wav": ".wav",
               "audio/mpeg": ".mp3", "audio/ogg": ".ogg", "audio/flac": ".flac",
               "model/gltf-binary": ".glb", "text/plain": ".txt",
               "text/markdown": ".md"}.get(str(it.get("mime") or ""), "")
        p = self.cache / f"{asset_id}{ext}"
        if not p.exists():
            try:
                p.write_bytes(self._get(url))
            except Exception:  # noqa: BLE001
                return None
        return p

    def recipe(self, recipe_id: str, version: int) -> Optional[dict]:
        module = recipe_id.split("/", 1)[0]
        if module not in self._recipes:
            self._recipes[module] = (self._json(f"/api/recipes?module={module}") or {}).get(
                "recipes") or []
        for r in self._recipes[module]:
            if r.get("id") == recipe_id and int(r.get("version") or -1) == int(version):
                return r
        return None

    def module(self, module_id: str) -> Optional[dict]:
        return self._json(f"/api/modules/{module_id}")


__all__ = ["HttpPort", "LocalPort"]
