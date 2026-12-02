# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Subscription quota readers — one per cloud CLI okuro routes to
#          (claude, codex, antigravity). A reader reads only what that
#          provider's terms let a third-party tool read. Codex: its own
#          session logs on this machine. Claude and Antigravity: nothing —
#          their logins are for their own apps only, so the reading says
#          "quota not available for <provider>" and carries no numbers. No
#          reader sends a CLI's token anywhere or presents itself as another
#          product's client.
# index:
#   def unavailable_reading (an installed CLI whose provider forbids the read)
#   def claude_reading   (unavailable — Anthropic: OAuth is for Claude Code only)
#   def codex_reading    (rate_limits on the newest ~/.codex/sessions event)
#   def google_reading   (unavailable — Google: third-party use of agy OAuth is a breach)
#   def read_all         (every reader; never raises)
# AGENT_HEADER_END -->
"""Subscription quota readers.

Every reader returns one ``Reading``::

    {"provider": "codex", "label": "OpenAI Codex", "plan": "plus",
     "state": "ok" | "absent" | "unavailable" | "error",
     "error": None | str, "observed_at": epoch, "source": "...",
     "windows": [{"window": "primary", "label": "5-hour session",
                  "used_pct": 10.0, "resets_at": epoch | None,
                  "window_s": 18000 | None}, ...],
     "spend": None | {"used": 0.0, "limit": 300.0, "currency": "USD"}}

``absent`` = the CLI is not on this machine — the overview hides it.
``unavailable`` = the CLI is here, but its provider's terms do not let a
third-party tool read the plan usage (checked 2026-11-30):

* Anthropic: OAuth "is intended exclusively for purchasers of Claude …
  subscription plans and is designed to support ordinary use of Claude Code
  and other native Anthropic applications", and developers "may not collect,
  store, or intermediate Claude.ai credentials or session tokens".
* Google: "Using third party software, tools, or services to access the
  Service … is a breach of this Agreement" (Antigravity terms; the Gemini
  CLI terms say the same of its OAuth).

So the reading names the provider and where its own app shows the numbers,
and carries no windows: never a guessed or stale number. Codex is read
passively from the session logs Codex itself writes on this machine — no
request, no token.
"""

from __future__ import annotations

import base64
import json
import logging
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

log = logging.getLogger("okuro.bridge.quota")

#: How many of the newest codex session files are searched for an event.
CODEX_FILES_SCANNED = 20
#: The state of a CLI whose provider forbids a third-party quota read.
UNAVAILABLE = "unavailable"

Reading = dict[str, Any]


def _home() -> Path:
    return Path.home()


def _iso(value: Any) -> Optional[float]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _reading(provider: str, label: str, source: str, **kw: Any) -> Reading:
    out: Reading = {"provider": provider, "label": label, "plan": None, "state": "ok",
                    "error": None, "observed_at": time.time(), "source": source,
                    "windows": [], "spend": None}
    out.update(kw)
    return out


def _installed(binary: str) -> Optional[str]:
    from okuro.system.provider_path import which

    return which(binary)


def unavailable_reading(provider: str, label: str, binary: str, where: str,
                        installed: Callable[[str], Optional[str]] = _installed) -> Reading:
    """The reading of a CLI whose provider's terms forbid a third-party quota
    read: ``absent`` when the CLI is not installed (the overview hides it),
    else ``unavailable`` with the sentence the UI shows. Reads no credential,
    sends no request. Pure but for the PATH lookup."""
    r = _reading(provider, label, "not read (provider terms)")
    if not installed(binary):
        return dict(r, state="absent")
    return dict(r, state=UNAVAILABLE, error=f"quota not available for {label} — {where}")


# ---- claude ------------------------------------------------------------------

def claude_reading(installed: Callable[[str], Optional[str]] = _installed) -> Reading:
    """Unavailable: Claude's login is Claude Code's own (Anthropic terms)."""
    return unavailable_reading("claude", "Claude", "claude",
                               "Anthropic keeps its login to Claude Code; /usage there shows it",
                               installed)


# ---- codex -------------------------------------------------------------------

def _codex_plan(home: Path) -> Optional[str]:
    """``chatgpt_plan_type`` from the id_token's claims — no signature check,
    the value is a label for display only."""
    try:
        tok = (json.loads((home / ".codex" / "auth.json").read_text()).get("tokens") or {})
        part = str(tok.get("id_token") or "").split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except (OSError, ValueError, IndexError):
        return None
    return (claims.get("https://api.openai.com/auth") or {}).get("chatgpt_plan_type")


def _codex_window(key: str, w: dict) -> dict:
    minutes = w.get("window_minutes")
    span = int(minutes) * 60 if minutes else None
    if span == 5 * 3600:
        label = "5-hour session"
    elif span == 7 * 86400:
        label = "Weekly"
    elif span:
        label = f"{span // 3600} h window" if span < 86400 else f"{span // 86400}-day window"
    else:
        label = key.title()
    return {"window": key, "label": label, "used_pct": float(w.get("used_percent") or 0),
            "resets_at": float(w["resets_at"]) if w.get("resets_at") else None, "window_s": span}


def parse_codex_line(line: str) -> Optional[tuple[float, dict]]:
    """(event time, rate_limits) from one rollout line, or None. Pure."""
    if '"rate_limits"' not in line:
        return None
    try:
        ev = json.loads(line)
    except ValueError:
        return None
    rl = (ev.get("payload") or {}).get("rate_limits")
    if not isinstance(rl, dict):
        return None
    return _iso(ev.get("timestamp")) or 0.0, rl


def codex_reading(home: Optional[Path] = None) -> Reading:
    home = home or _home()
    r = _reading("codex", "OpenAI Codex", "~/.codex/sessions (last codex run)")
    if not (home / ".codex" / "auth.json").exists():
        return dict(r, state="absent")
    r["plan"] = _codex_plan(home)
    files = sorted((home / ".codex" / "sessions").glob("*/*/*/*.jsonl"),
                   key=lambda p: p.stat().st_mtime, reverse=True)[:CODEX_FILES_SCANNED]
    for path in files:
        try:
            lines = path.read_text(errors="replace").splitlines()
        except OSError:
            continue
        for line in reversed(lines):
            hit = parse_codex_line(line)
            if hit is None:
                continue
            at, rl = hit
            windows = [_codex_window(k, rl[k]) for k in ("primary", "secondary")
                       if isinstance(rl.get(k), dict)]
            credits = rl.get("credits") or {}
            spend = None
            if credits.get("has_credits"):
                try:
                    spend = {"used": None, "limit": float(credits.get("balance") or 0),
                             "currency": "credits", "label": "Credit balance"}
                except ValueError:
                    spend = None
            # passive: the numbers are as of the event, not as of now
            return dict(r, observed_at=at or path.stat().st_mtime, windows=windows, spend=spend)
    return dict(r, state="error", error="no codex session has reported rate limits yet")


# ---- google (antigravity) ----------------------------------------------------

def google_reading(installed: Callable[[str], Optional[str]] = _installed) -> Reading:
    """Unavailable: Antigravity's login is Antigravity's own (Google terms)."""
    return unavailable_reading("google", "Google Antigravity", "agy",
                               "Google keeps its login to Antigravity; its model picker shows it",
                               installed)


READERS: dict[str, Callable[[], Reading]] = {
    "claude": claude_reading,
    "codex": codex_reading,
    "google": google_reading,
}


def read_all(providers: Optional[list[str]] = None) -> list[Reading]:
    """Every reader, in order. A reader that raises becomes an error reading."""
    out = []
    for name, reader in READERS.items():
        if providers and name not in providers:
            continue
        try:
            out.append(reader())
        except Exception as exc:  # noqa: BLE001
            log.exception("quota reader %s failed", name)
            out.append(_reading(name, name.title(), "", state="error", error=str(exc)))
    return out
