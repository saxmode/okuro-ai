# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: ONE owner_voice_block: the owner's communication profile (patterns,
#          preferred formats, things to avoid, pet peeves) rendered as a prompt
#          block for the places that ALREADY use an LLM for owner-facing prose
#          (task reports, tailored artifacts). Replaces the copies that each
#          parsed the profile themselves. Phone words for system messages are
#          written by okuro.notify.humanize (facts only, checked).
# index: def owner_rules / def owner_voice_block
# AGENT_HEADER_END -->
"""The owner's voice, for LLM prose only.

Where okuro writes prose with a model, the profile reaches the prompt through
this one function, so a profile change reaches every such prompt the same way.
(Since 2026-11-12 the owner's phone words are model-written too —
okuro.notify.humanize, which uses facts only and falls back to the template.)
"""

from __future__ import annotations

from typing import Optional


def _texts(items, limit: int) -> list[str]:
    if not isinstance(items, list):
        return []
    out: list[str] = []
    for item in items:
        if isinstance(item, str):
            t = item.strip()
        elif isinstance(item, dict):
            t = str(item.get("rule", "")).strip()
        else:
            t = ""
        if t and t not in out:
            out.append(t)
        if len(out) >= limit:
            break
    return out


def owner_rules(profile: Optional[dict] = None, *, limit: int = 4) -> tuple[list[str], list[str]]:
    """``(do, avoid)`` from the profile: patterns + preferred formats, then
    things to avoid + pet peeves; each source capped at ``limit``. Empty lists
    when the profile is missing (a fresh install)."""
    if profile is None:
        try:
            from okuro.yu.profile import get_profile_raw

            profile = get_profile_raw() or {}
        except Exception:  # noqa: BLE001 — no profile: callers no-op
            return [], []
    if not isinstance(profile, dict) or not profile:
        return [], []
    comm = profile.get("communication") if isinstance(profile.get("communication"), dict) else {}
    fmt = comm.get("format_preferences") if isinstance(comm.get("format_preferences"), dict) else {}
    do = _texts(comm.get("patterns"), limit)
    do.extend(t for t in _texts(fmt.get("preferred"), limit) if t not in do)
    avoid = _texts(fmt.get("avoid"), limit)
    avoid.extend(t for t in _texts(comm.get("pet_peeves"), limit) if t not in avoid)
    return do, avoid


def owner_voice_block(*, heading: str, style: str = "inline", limit: int = 4, footer: str = "",
                      profile: Optional[dict] = None) -> str:
    """The prompt block. ``style`` ``inline``: ``**Do:** a; b`` (dense, for a
    prompt that already carries the bootstrap contract); ``bullets``: a
    ``Do:`` / ``- rule`` list. Returns "" without a profile."""
    do, avoid = owner_rules(profile, limit=limit)
    if not do and not avoid:
        return ""
    parts = [heading]
    if style == "bullets":
        if do:
            parts.append("Do:")
            parts.extend(f"- {t}" for t in do)
        if avoid:
            parts.append("Avoid:")
            parts.extend(f"- {t}" for t in avoid)
    else:
        if do:
            parts.append(f"**Do:** {'; '.join(do)}")
        if avoid:
            parts.append(f"**Avoid:** {'; '.join(avoid)}")
    parts.append(footer)
    return "\n".join(parts)


__all__ = ["owner_rules", "owner_voice_block"]
