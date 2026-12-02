# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: ONE vocabulary map: okuro's internal words → the plain words the
#          owner reads (lease → GPU reservation, headroom → safety margin …),
#          plus the helpers templates use for program names, GPU names, sizes
#          and durations, and scrub() for free text (reminders) that must
#          become a plain headline.
# index:
#   VOCAB / def plain        (word map; plain() rewrites a phrase)
#   def program_name         (holder identity → the program's display name)
#   def gpu_names / gpu_name   (conventions.gpus names: ALPHA / BETA, else "GPU n")
#   def gb / minutes / clock
#   def scrub                (free text → headline-safe one-liner)
# AGENT_HEADER_END -->
"""Plain words for system messages.

The GPU page mirrors :data:`VOCAB` in ``web/frontend/src/lib/plain-words.ts``;
``tests/notify/test_vocab_parity.py`` keeps the two equal.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Optional

#: internal term → plain words. Keys are lower case; plain() keeps the case
#: of the first letter.
VOCAB: dict[str, str] = {
    "lease": "GPU reservation",
    "leases": "GPU reservations",
    "leased": "reserved",
    "booking": "reservation",
    "booked": "reserved",
    "headroom": "safety margin",
    "desktop reserve": "space kept for the screen",
    "admissible": "usable",
    "usable": "usable",
    "user_program": "program",
    "user program": "program",
    "intruder": "program",
    "tenant": "okuro service",
    "okuro_tenant": "okuro service",
    "overcommit": "over-reserved",
    "overcommitted": "over-reserved",
    "evict": "unload",
    "evicted": "unloaded",
    "vram": "GPU memory",
    "queue": "waiting line",
    "night rule": "night rule",
    "governor": "idle unloader",
    "runtime": "AI program",
}

#: whole words only — never inside an identifier (``okuro.lease``, ``lease_id``)
_WORD = re.compile(r"(?<![\w.])(" + "|".join(sorted((re.escape(k) for k in VOCAB), key=len,
                                                     reverse=True)) + r")(?!\w|\.\w)", re.I)
_GPU = re.compile(r"(?<![\w.])gpu(\d)(?!\w|\.\w)")


def plain(text: str) -> str:
    """Rewrite every internal word in ``text`` with its plain word, and
    ``gpu0`` with ``GPU 0``."""
    def sub(m: re.Match) -> str:
        word = VOCAB[m.group(0).lower()]
        return word[0].upper() + word[1:] if m.group(0)[0].isupper() else word
    return _GPU.sub(lambda m: gpu_name(int(m.group(1))), _WORD.sub(sub, str(text or "")))


#: Executable → display name, for programs whose binary name is not what the
#: owner calls them. Anything else: CamelCase split, ".exe"/"-bin" dropped.
PROGRAM_NAMES: dict[str, str] = {
    "bitwigstudio": "Bitwig Studio",
    "bitwig-studio": "Bitwig Studio",
    "resolve": "DaVinci Resolve",
    "blender": "Blender",
    "steam": "Steam",
    "obs": "OBS Studio",
    "python3": "a Python program",
    "python": "a Python program",
}


def program_name(identity: str) -> str:
    """A GPU holder identity (``org.gnome.Shell@x11.service · BitwigStudio``,
    ``comfyui (container)``, ``Xorg``) → the program's display name. Never a
    unit name, pid or path."""
    s = str(identity or "").strip()
    if " · " in s:
        s = s.rsplit(" · ", 1)[1]
    if s.endswith(" (container)"):
        s = s[: -len(" (container)")]
    s = re.sub(r"\.(service|scope|slice)$", "", s)
    s = s.rsplit("/", 1)[-1]
    s = re.sub(r"(\.exe|-bin|\.bin|\.AppImage)$", "", s, flags=re.I)
    key = s.lower()
    if key in PROGRAM_NAMES:
        return PROGRAM_NAMES[key]
    if re.fullmatch(r"\d+", s) or not s:
        return "a program"
    spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", s)
    return spaced.replace("_", " ")


def gpu_names(conv: Optional[dict] = None) -> dict[int, str]:
    """``{index: name}`` from ``conventions.gpus`` (``[{id: 0, name: ALPHA}, …]``);
    empty when nothing is configured."""
    try:
        from okuro.inference.gpu_governor import _conv

        rows = _conv("gpus", None, conv) or []
    except Exception:  # noqa: BLE001 — a missing config falls back to "GPU n"
        return {}
    out = {}
    for r in rows if isinstance(rows, list) else []:
        if isinstance(r, dict) and r.get("id") is not None and str(r.get("name") or "").strip():
            try:
                out[int(r["id"])] = str(r["name"]).strip()
            except (TypeError, ValueError):
                continue
    return out


def gpu_name(index, conv: Optional[dict] = None) -> str:
    """The GPU's configured name (``ALPHA``), else ``GPU n``."""
    if index is None:
        return "the GPU"
    return gpu_names(conv).get(int(index)) or f"GPU {int(index)}"


def gb(value) -> str:
    v = float(value or 0.0)
    return f"{v:.1f} GB"


def minutes(seconds: float) -> str:
    s = max(0.0, float(seconds or 0.0))
    if s < 90:
        return f"{s:.0f} seconds"
    if s < 5400:
        return f"{s / 60:.0f} minutes"
    return f"{s / 3600:.1f} hours"


def clock(ts: Optional[float], tz: Optional[str] = None) -> str:
    """``HH:MM`` local time."""
    if ts is None:
        return "?"
    if tz:
        try:
            from zoneinfo import ZoneInfo

            return datetime.fromtimestamp(float(ts), ZoneInfo(tz)).strftime("%H:%M")
        except Exception:  # noqa: BLE001 — unknown zone: local time
            pass
    return datetime.fromtimestamp(float(ts)).astimezone().strftime("%H:%M")


_SCRUB = (
    (re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I), ""),
    (re.compile(r"\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{8,}\b", re.I), ""),
    (re.compile(r"\(?\bpids?\s*[:=]?\s*\d+\)?", re.I), ""),
    (re.compile(r"[\w@.:-]+\.(service|scope|slice|timer|socket)\b"), ""),
    (re.compile(r"\bgpu(\d)\b"), lambda m: gpu_name(int(m.group(1)))),
    (re.compile(r"\b(user_programs?|blocked_by|ledger)\b", re.I), "program"),
)


def scrub(text: str, limit: int = 90) -> tuple[str, str]:
    """Free text → ``(headline, rest)``: the first sentence/line in plain words,
    raw IDs/pids/unit names removed, cut at ``limit``; ``rest`` is the full
    original text when anything was dropped (it goes to details)."""
    raw = str(text or "").strip()
    first = re.split(r"(?<=[.!?])\s+|\n", raw, maxsplit=1)[0].strip()
    head = plain(first)
    for rx, rep in _SCRUB:
        head = rx.sub(rep, head)
    head = re.sub(r"\s{2,}", " ", head).strip(" ·,;:—-")
    if len(head) > limit:
        head = head[: limit - 1].rsplit(" ", 1)[0].rstrip(" ,;:—-") + "…"
    if not head:
        head = "Reminder"
    rest = raw if head != raw else ""
    return head, rest


__all__ = ["PROGRAM_NAMES", "VOCAB", "clock", "gb", "gpu_name", "gpu_names", "minutes", "plain",
           "program_name", "scrub"]
