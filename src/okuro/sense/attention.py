# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Who may write the owner's ATTENTION state — one guard for every
#   route that records "the owner looked at X" (inbox impressions, surface
#   visits, tour offered).
# index: imports | AUTOMATION_HEADER | def is_automated
# AGENT_HEADER_END -->
"""Who may write the owner's attention state.

THE CLASS, measured 2026-11-19. okuro keeps three records of the owner's
attention, and each one is read later as if a human produced it:

    inbox_impressions   "he opened the inbox"  -> the engagement readout
    surface_visits      "since you last looked" -> the delta a screen shows
    tour seen           "this version was offered" -> the tour never returns

Every browser that loads the app can write them, and three kinds of reader are
not the owner: the shell gates (vite proxies their ``/api`` to the live daemon
on 13333), agent sessions that walk the app headless, and Playwright MCP
browsers. One headless walk of 85 views fired 168 inbox reads, each of which
used to log an impression.

THE RULE: a request that identifies itself as automation reads normally and
writes no attention state. Automation is recognised two ways:

- the ``X-Okuro-Automation: 1`` header, which a tool can set on purpose, and
- the ``HeadlessChrome`` user agent, which every headless Chromium sends
  (measured with Playwright 2026-11-19, old and new headless alike).

The owner's own surfaces never match: the desktop app is QtWebEngine and a
phone or desktop browser reports its own product name.

It does not try to be clever about anything else. A headed browser driven by a
script is indistinguishable from the owner and is not caught; that is the
residual, stated here so nobody mistakes this for a proof.
"""

from __future__ import annotations

from collections.abc import Mapping

#: Set to "1" by any tool that drives the app and must not count as the owner.
AUTOMATION_HEADER = "x-okuro-automation"

_UA_MARKERS = ("HeadlessChrome",)
_TRUE = {"1", "true", "yes"}


def is_automated(headers: Mapping[str, str] | None) -> bool:
    """True when the request says it is automation, by header or user agent.

    Takes any case-insensitive or plain mapping (Starlette's ``Headers`` is
    one), so the sense layer does not import the web framework.
    """
    if not headers:
        return False
    flag = headers.get(AUTOMATION_HEADER) or headers.get("X-Okuro-Automation") or ""
    if flag.strip().lower() in _TRUE:
        return True
    ua = headers.get("user-agent") or headers.get("User-Agent") or ""
    return any(m in ua for m in _UA_MARKERS)
