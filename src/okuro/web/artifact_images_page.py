# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Serves an artifact image by id — the bytes from okuro's blob store,
#          the provenance (where it was taken) as JSON. Read-only.
# index:
#   router: GET /api/artifact-images/{id} · GET /api/artifact-images/{id}/meta
# AGENT_HEADER_END -->
"""Artifact image routes. Bearer-gated like every /api route; the markdown
renderer tokenizes /api/ image sources (markdown-content.tsx), so an <img>
in a report loads without a header."""

from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

router = APIRouter(prefix="/api/artifact-images", tags=["artifacts"])


def _load(image_id: str):
    from okuro.sense.artifact_images import get_image

    found = get_image(image_id)
    if not found:
        raise HTTPException(404, "image not found")
    return found


@router.get("/{image_id}")
def api_artifact_image(image_id: str):
    data, mime, _row = _load(image_id)
    # content-addressed and never rewritten: cache for good
    return Response(content=data, media_type=mime,
                    headers={"Cache-Control": "private, max-age=31536000, immutable"})


@router.get("/{image_id}/meta")
def api_artifact_image_meta(image_id: str):
    _data, _mime, row = _load(image_id)
    row = dict(row)
    row["capture"] = json.loads(row.pop("capture_json") or "{}")
    return row


__all__ = ["router"]
