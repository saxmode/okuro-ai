# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro.vision — the ONE place an image becomes text. Corpus sync
#   (Confluence attachments, local folders) and file ingest all call
#   describe_image; none of them talks to a vision model directly.
# index: from describe
# AGENT_HEADER_END -->
"""Image → text, one seam for every call site. See :mod:`okuro.vision.describe`."""

from okuro.vision.describe import (
    CLOUD_NEEDS_EXPLICIT,
    CaptionError,
    CaptionResult,
    CaptionRun,
    bound_run,
    caption_cap,
    caption_run,
    cloud_captions_allowed,
    cached_caption,
    current_run,
    describe_image,
    estimate,
    image_sha256,
    plan,
)

__all__ = [
    "CLOUD_NEEDS_EXPLICIT",
    "CaptionError",
    "CaptionResult",
    "CaptionRun",
    "bound_run",
    "caption_cap",
    "caption_run",
    "cloud_captions_allowed",
    "cached_caption",
    "current_run",
    "describe_image",
    "estimate",
    "image_sha256",
    "plan",
]
