# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Fixed templates: one Notice → what each channel shows. ntfy (title,
#          body, priority, tags) · desktop (summary, body, urgency) · bootstrap
#          (entry for the next agent) · push (title, one-line body, url, tag)
#          · CLI text. Same order everywhere: headline, action, options,
#          details (folded / last).
# index:
#   NTFY_PRIORITY / NTFY_TAGS / DESKTOP_URGENCY / PUSH_URGENCY   (severity mapping)
#   def body_lines / def ntfy / def desktop / def bootstrap / def push / def cli
# AGENT_HEADER_END -->
"""Renderers. No channel invents its own wording: each one lays out the same
four parts of a :class:`~okuro.notify.notice.Notice` in a fixed order.

Severity → channel loudness (``urgent`` only for real problems)::

    severity  ntfy priority    desktop urgency   push Urgency
    info      2 low            low               low
    normal    3 default        normal            normal
    warning   4 high           normal            normal
    urgent    5 urgent         critical          high
"""

from __future__ import annotations

from typing import Optional

from .notice import INFO, NORMAL, URGENT, WARNING, Notice

NTFY_PRIORITY = {INFO: 2, NORMAL: 3, WARNING: 4, URGENT: 5}
NTFY_TAGS = {INFO: "information_source", NORMAL: "bell", WARNING: "warning",
             URGENT: "rotating_light"}
DESKTOP_URGENCY = {INFO: "low", NORMAL: "normal", WARNING: "normal", URGENT: "critical"}
#: okuro.sense.channels Message.urgency (1–5) that maps to DESKTOP_URGENCY.
CHANNEL_URGENCY = {INFO: 2, NORMAL: 3, WARNING: 3, URGENT: 5}
#: Web Push ``Urgency`` header (RFC 8030 §5.3): only urgent asks the phone to wake now.
PUSH_URGENCY = {INFO: "low", NORMAL: "normal", WARNING: "normal", URGENT: "high"}
PUSH_BODY_MAX = 240
PUSH_TAG_MAX = 120


def _options(n: Notice) -> list[str]:
    out = []
    for i, o in enumerate(n.options):
        out.append(f"• {o}" + (" (recommended)" if n.recommended == i else ""))
    return out


def body_lines(n: Notice, *, details: bool = True) -> list[str]:
    """action · options · details — the part under the headline."""
    lines = [n.action]
    if n.options:
        lines += ["", "Options:"] + _options(n)
    if details and n.details:
        lines += ["", "Details:", n.details]
    return lines


def ntfy(n: Notice) -> dict:
    """``{title, body, priority, tags}`` for one ntfy post."""
    return {"title": n.headline, "body": "\n".join(body_lines(n))[:3500],
            "priority": NTFY_PRIORITY[n.severity], "tags": NTFY_TAGS[n.severity]}


def desktop(n: Notice) -> dict:
    """``{summary, body, urgency}`` for notify-send. Details stay folded
    (they are in the bootstrap entry and the CLI, not on a pop-up)."""
    return {"summary": n.headline, "body": "\n".join(body_lines(n, details=False)),
            "urgency": DESKTOP_URGENCY[n.severity]}


def bootstrap(n: Notice) -> dict:
    """The entry the next agent's bootstrap reads: the full notice plus the
    ``title``/``body`` pair older readers of the queue expect."""
    return {"title": n.headline, "body": "\n".join(body_lines(n)), "notice": n.to_dict()}


def push(n: Notice, words: Optional[dict] = None) -> dict:
    """``{title, body, url, tag}`` — the JSON okuro's service worker (sw.js)
    shows. ``words``: the humanized ``{title, body}`` (okuro.notify.humanize —
    one normal sentence: what happened, why it matters). Without them: the
    headline and the action. Options and details are in okuro, where the tap
    (``url``) opens. ``tag`` is the dedupe key, so a newer notification for the
    same problem replaces the older one on the phone."""
    title = (words or {}).get("title") or n.headline
    body = (words or {}).get("body") or n.action
    return {"title": title, "body": " ".join(str(body).split())[:PUSH_BODY_MAX],
            "url": n.link or "/", "tag": n.dedupe_key[:PUSH_TAG_MAX]}


def cli(n: Notice) -> str:
    """Terminal text: headline, then everything else indented."""
    lines = [n.headline, f"  → {n.action}"]
    if n.options:
        lines.append("  Options:")
        lines += [f"    {o}" for o in _options(n)]
    if n.details:
        lines.append("  Details:")
        lines += [f"    {ln}" for ln in n.details.splitlines()]
    return "\n".join(lines)


__all__ = ["CHANNEL_URGENCY", "DESKTOP_URGENCY", "NTFY_PRIORITY", "NTFY_TAGS", "PUSH_URGENCY",
           "body_lines", "bootstrap", "cli", "desktop", "ntfy", "push"]
