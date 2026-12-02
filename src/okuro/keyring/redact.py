# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: THE redaction seam — no keyring secret value is ever persisted or
#   broadcast. Replaces any substring equal to a current keyring value with
#   [secret:<name>] in tool args/results, assistant text, transcript lines,
#   trace rows, SSE frames and view packets, for every session type.
# index: constants | _Secrets cache | invalidate | redact_text | redact |
#   redact_event | redact_tool_args | contains_secret
# AGENT_HEADER_END -->
"""No secret value may end up in a transcript (owner rule, 2026-10-14).

ONE function family, called at every place okuro persists or broadcasts what
a session said or did — see the callers of :func:`redact_event`. It compares
in memory only: values are loaded from the keyring once, kept in this process,
and never logged, hashed, measured or written anywhere.

CACHE. The value set is reloaded when the vault changes: ``KeyringStorage``
calls :func:`invalidate` after every save in THIS process, and the vault
file's mtime is re-checked at most once a second so a ``keyring_set`` in
another process (CLI, daemon) is picked up too.

LIMITS, stated so nobody relies on more:
* values shorter than :data:`MIN_LEN` are not redacted (they would match
  ordinary words);
* a locked or unreadable vault yields no values — nothing can be redacted
  until it opens (logged once, without detail);
* a value split across two streamed token deltas is not caught in the
  deltas — the message's final text is;
* CONFIG IS NOT A SECRET: the vault also holds plain configuration — an
  absolute path (``TM_CORTEX_ROOT``) or a URL with no credentials and no
  query (``COMFYUI_URL``). Redacting those rewrote every path in ~985
  sessions (measured 2026-10-14) and protects nothing, so
  :func:`is_plain_config` values are skipped. A URL carrying a user,
  password, query or fragment IS redacted.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from typing import Any, Callable, Mapping, Optional
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

#: Shorter values would match ordinary text.
MIN_LEN = 8

#: Tool names whose ARGUMENTS carry a secret value (before it is in the vault).
_SETTER_TOOLS = frozenset({"keyring_set", "mcp__okuro__keyring_set"})

_RECHECK_SEC = 1.0


_PATH = re.compile(r"(/|~/)\S*")


def is_plain_config(value: str) -> bool:
    """True for a vault value that is configuration, not a secret: an absolute
    path, or a URL with no user, password, query or fragment."""
    if _PATH.fullmatch(value):
        return True
    try:
        u = urlsplit(value)
    except ValueError:
        return False
    return bool(
        u.scheme and u.netloc and not (u.username or u.password or u.query or u.fragment)
    )


def _placeholder(name: str) -> str:
    return f"[secret:{name}]"


def _default_loader() -> tuple[Optional[float], dict[str, str]]:
    """(vault mtime, {name: value}) from okuro's keyring. Never raises."""
    from okuro.keyring.storage import KeyringStorage

    storage = KeyringStorage()
    try:
        mtime = storage.keys_file.stat().st_mtime if storage.keys_file.exists() else None
    except OSError:
        mtime = None
    return mtime, storage.get_all_keys()


def _default_mtime() -> Optional[float]:
    from okuro.keyring.storage import KeyringStorage

    path = KeyringStorage().keys_file
    try:
        return path.stat().st_mtime if path.exists() else None
    except OSError:
        return None


class _Secrets:
    """The current value set, compiled into one pattern. Thread-safe."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pattern: Optional[re.Pattern[str]] = None
        self._names: dict[str, str] = {}
        self._loaded = False
        self._mtime: Optional[float] = None
        self._checked_at = 0.0
        self._warned = False
        self.loader: Callable[[], tuple[Optional[float], dict[str, str]]] = _default_loader
        self.mtime_probe: Callable[[], Optional[float]] = _default_mtime

    def invalidate(self) -> None:
        with self._lock:
            self._loaded = False

    def _reload(self) -> None:
        try:
            mtime, keys = self.loader()
        except Exception:  # noqa: BLE001 — a locked vault must not break a write
            if not self._warned:
                logger.warning("secret redaction: keyring unreadable, nothing to redact yet")
                self._warned = True
            mtime, keys = None, {}
        names: dict[str, str] = {}
        for name, value in sorted(keys.items()):
            if not isinstance(value, str) or len(value) < MIN_LEN or is_plain_config(value):
                continue
            names.setdefault(value, name)
            # The same value as it appears INSIDE a JSON string (a quote or a
            # backslash in it is escaped there): content_json, args JSON.
            escaped = json.dumps(value)[1:-1]
            if escaped != value:
                names.setdefault(escaped, name)
        self._names = names
        self._pattern = (
            re.compile("|".join(re.escape(v) for v in sorted(names, key=len, reverse=True)))
            if names
            else None
        )
        self._mtime = mtime
        self._loaded = True
        self._checked_at = time.monotonic()

    def current(self) -> tuple[Optional[re.Pattern[str]], dict[str, str]]:
        with self._lock:
            now = time.monotonic()
            if self._loaded and now - self._checked_at >= _RECHECK_SEC:
                self._checked_at = now
                try:
                    if self.mtime_probe() != self._mtime:
                        self._loaded = False
                except Exception:  # noqa: BLE001
                    pass
            if not self._loaded:
                self._reload()
            return self._pattern, self._names


_SECRETS = _Secrets()


def invalidate() -> None:
    """The vault changed — reload the value set on the next redaction."""
    _SECRETS.invalidate()


def redact_text(text: Any) -> Any:
    """``text`` with every current secret value replaced; non-str unchanged."""
    if not isinstance(text, str) or len(text) < MIN_LEN:
        return text
    pattern, names = _SECRETS.current()
    if pattern is None:
        return text
    return pattern.sub(lambda m: _placeholder(names[m.group(0)]), text)


def redact_text_loaded(text: Any) -> Any:
    """:func:`redact_text` against the value set ALREADY loaded, never loading.

    For the log record factory (okuro.system.log_redact): a load can log, and
    a log record must not wait on — or re-enter — the lock a load holds. A
    process that has not redacted anything yet has nothing loaded, so its log
    lines get only the shape patterns there.
    """
    pattern, names = _SECRETS._pattern, _SECRETS._names
    if pattern is None or not isinstance(text, str) or len(text) < MIN_LEN:
        return text
    return pattern.sub(lambda m: _placeholder(names.get(m.group(0), "?")), text)


def redact(obj: Any) -> Any:
    """A copy of ``obj`` (str / dict / list / tuple, nested) with every secret
    value in its STRINGS replaced. Keys are kept as they are."""
    if isinstance(obj, str):
        return redact_text(obj)
    if isinstance(obj, Mapping):
        return {k: redact(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact(v) for v in obj]
    if isinstance(obj, tuple):
        return tuple(redact(v) for v in obj)
    return obj


def redact_tool_args(tool_name: Optional[str], args: Any) -> Any:
    """Arguments of one tool call, safe to persist or show.

    ``keyring_set``'s ``value`` is replaced structurally: it is a secret
    before it is in the vault, so the value scan cannot know it yet.
    """
    out = redact(args)
    if tool_name in _SETTER_TOOLS and isinstance(out, dict) and "value" in out:
        out = {**out, "value": _placeholder(str(out.get("name") or "?"))}
    return out


def redact_event(event: Any) -> Any:
    """One stream / gate / registry event, safe to persist or broadcast."""
    if not isinstance(event, Mapping):
        return redact(event)
    out = redact(event)
    tool = out.get("tool_name")
    if tool in _SETTER_TOOLS:
        if isinstance(out.get("args"), dict):
            out["args"] = redact_tool_args(tool, out["args"])
        # A setter's arguments streamed as they are written carry the value.
        if out.get("type") == "tool_input_delta":
            out["partial_json"] = ""
    return out


def contains_secret(text: Any) -> Optional[str]:
    """The NAME of the first secret found in ``text``, else ``None`` (audit)."""
    if not isinstance(text, str) or len(text) < MIN_LEN:
        return None
    pattern, names = _SECRETS.current()
    if pattern is None:
        return None
    m = pattern.search(text)
    return names[m.group(0)] if m else None


__all__ = [
    "MIN_LEN",
    "contains_secret",
    "is_plain_config",
    "invalidate",
    "redact",
    "redact_event",
    "redact_text",
    "redact_text_loaded",
    "redact_tool_args",
]
