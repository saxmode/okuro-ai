# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: What is left of after-the-fact booking: the ``gpu.standing`` config
#          the invariant guard still reads (its G0a grace). Standing leases
#          (an okuro service booked AFTER it loaded) were removed in slotline
#          step 3a — every okuro GPU load asks before it loads (R1,
#          gpu_hold); real-use booking was removed in step 2a (R2).
# index:
#   config          def standing_config
# AGENT_HEADER_END -->
"""After-the-fact booking — removed.

Standing leases (W2, an okuro service unit booked at what it held once it had
loaded unasked) were removed in slotline step 3a: okuro-embed, the embed
client's in-process fallback and cortex rerank acquire a lease BEFORE their
model goes onto a card (gpu_hold, R1). The GPU owner ends any standing lease
left from before (GpuService._end_standing_leases). Real-use booking (W3) was
removed in step 2a (target design R1/R2/R4).
"""

from __future__ import annotations

import logging
import time
from typing import Callable, Optional

log = logging.getLogger("okuro.inference.gpu_booking")

SETTLE_S = 300.0
HEADROOM_GB = 2.0
STABLE_GB = 0.5
#: With a request waiting for the GPU, use stable this long is enough to book
#: a whole-GPU lease at real use (instead of ``settle_s``).
WAITER_STABLE_S = 30.0
#: Change in booked GB that is worth a write (no churn on noise).
_EPS_GB = 0.25
#: A standing lease books DOWN only after its unit held at least this much
#: less for :data:`STANDING_SHRINK_S` — then at the window's highest use. Up
#: it goes at once (the bytes are already on the card). Measured 2026-11-16:
#: okuro-embed (1.4-3.6 GB, batch by batch) was resized every 5-30 s, ~200
#: grown/shrunk rows a day and three false "overcommitted" alerts.
STANDING_SHRINK_GB = 0.5
STANDING_SHRINK_S = 120.0
#: An attributed use at or below this is "nothing loaded" — not a measurement.
_MIN_ATTRIBUTED_GB = 0.1
STANDING_ADOPT_AFTER_S = 60.0
STANDING_TTL_S = 300.0


def _conv(key: str, default=None, conv: Optional[dict] = None):
    from okuro.inference.gpu_governor import _conv as conv_get

    return conv_get(key, default, conv)


def standing_config(conv: Optional[dict] = None) -> dict:
    """``gpu.standing``: ``{enabled, adopt_after_s}``."""
    raw = _conv("gpu.standing", None, conv) or {}
    raw = raw if isinstance(raw, dict) else {}
    return {"enabled": bool(raw.get("enabled", True)),
            "adopt_after_s": float(raw.get("adopt_after_s", STANDING_ADOPT_AFTER_S))}


__all__ = ["HEADROOM_GB", "SETTLE_S", "STABLE_GB", "WAITER_STABLE_S", "standing_config"]
