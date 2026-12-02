# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: okuro.notify — the owner-facing system-message layer: Notice (what
#          a message says), templates (fixed wording per message type),
#          render (per channel), deliver (audience guard, dedupe, transport),
#          push + webpush (okuro's own phone notifications: devices, keys,
#          RFC 8291/8292), owner (an owner notice = ONE queue item per
#          problem, at most one push per item — the door every owner source
#          uses), owner_voice (the one profile → prompt block for LLM prose).
# index: re-exports
# AGENT_HEADER_END -->
"""okuro.notify — fixed-template system messages (owner ruling 2026-10-04:
no AI for system messages, nothing cryptic). Named ``notify`` because
``okuro.voice`` is the speech (STT/TTS) package.

The only modules allowed to call ntfy, notify-send, the desktop channel or
web push sending are this package and the transports it wraps
(tests/notify/test_lint.py).
"""

from .deliver import CHANNELS, SentLog, Transports, send
from .notice import AGENT, INFO, NORMAL, NOTHING_TO_DO, OWNER, URGENT, WARNING, Notice

__all__ = ["AGENT", "CHANNELS", "INFO", "NORMAL", "NOTHING_TO_DO", "Notice", "OWNER", "SentLog",
           "Transports", "URGENT", "WARNING", "send"]
