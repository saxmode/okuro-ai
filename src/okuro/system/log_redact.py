# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Mask credentials in every log record okuro emits, before any handler sees it.
# index: none
# AGENT_HEADER_END -->
"""No secret reaches a log — masked where every record is born.

WHY THIS EXISTS, measured 2026-09-24. The Telegram Bot API carries the bot
token in the URL PATH (``/bot<token>/getUpdates``), httpx logs every request
URL at INFO, and okuro-daemon logs at INFO — so the live token went to journald
every 30 seconds, and from there into six agent transcripts that had read the
journal. The token itself was stored correctly, in the keyring; the leak was the
LOG. The same shape was live in a second place: uvicorn's access log wrote the
per-session chat bearer that rides in ``?t=``.

THE CLASS is "a credential inside a string that a library logs", so the fix is
not a per-library quiet switch — that closes httpx and leaves the next library,
and the exception message that repeats the URL, open. It sits at the one point
every record passes through: the LogRecord FACTORY. Handlers are configured in
nine places across okuro and uvicorn installs its own; a factory is global to
the process, so it covers all of them, including handlers added later.

THREE PARTS OF A RECORD CAN CARRY A SECRET, AND ALL THREE ARE MASKED:
  * ``msg``      — a pre-formatted f-string message
  * ``args``     — ``%``-args; httpx passes an ``httpx.URL`` OBJECT, not a str.
                   Each arg is masked in place rather than collapsed into the
                   message, because uvicorn's access formatter reads the args
                   TUPLE by position and would break without it.
  * exceptions   — ``HTTPStatusError`` repeats the full URL in its text. The
                   traceback is rendered here, masked, into ``exc_text``, which
                   ``logging.Formatter`` uses as-is when it is already set.

WHAT IT DOES NOT CLAIM. Patterns catch credentials by SHAPE; a secret with no
recognisable shape, logged bare, passes. It is the backstop under "never log a
secret", not a licence to.
"""

from __future__ import annotations

import logging
import re
import traceback

MASK = "<redacted>"

# Short values are not credentials, and masking them would make logs lie about
# ordinary parameters (`t=0` is a deck frame, `key=a` a sort key).
_MIN = 8

_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Telegram-style token in a URL path: /bot<id>:<secret>
    (re.compile(r"(/bot)\d{5,}:[A-Za-z0-9_-]{20,}"), r"\1" + MASK),
    # user:password@ in any URL
    (re.compile(r"(\b[a-zA-Z][a-zA-Z0-9+.-]*://[^/\s:@]+:)[^@\s/]+@"), r"\1" + MASK + "@"),
    # credential-named query parameters. `t` is okuro's own per-session bearer.
    (re.compile(
        r"([?&;](?:api[_-]?key|apikey|key|access[_-]?token|refresh[_-]?token|id[_-]?token"
        r"|token|t|secret|client[_-]?secret|password|passwd|pwd|auth|sig|signature|code)=)"
        r"[^&#\s\"'<>]{" + str(_MIN) + r",}", re.IGNORECASE), r"\1" + MASK),
    # Authorization: Bearer / Basic, and api-key headers
    (re.compile(r"(\b(?:bearer|basic)\s+)[A-Za-z0-9._~+/=-]{16,}", re.IGNORECASE), r"\1" + MASK),
    (re.compile(r"((?:x-api-key|api-key|x-auth-token|x-keyring-session)[\"']?\s*[:=]\s*[\"']?)"
                r"[^\s\"',}]{" + str(_MIN) + r",}", re.IGNORECASE), r"\1" + MASK),
    # well-known key formats, wherever they appear
    (re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{20,}"), MASK),            # OpenAI / Anthropic
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"), MASK),                # GitHub
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{30,}"), MASK),
    (re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}"), MASK),                  # GitLab
    (re.compile(r"\bhf_[A-Za-z0-9]{30,}"), MASK),                       # Hugging Face
    (re.compile(r"\bgsk_[A-Za-z0-9]{30,}"), MASK),                      # Groq
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"), MASK),              # Slack
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), MASK),                        # AWS access key id
    (re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"), MASK),                   # Google API key
)


def redact(text: str) -> str:
    """``text`` with every credential-shaped substring replaced by ``<redacted>``."""
    for pattern, repl in _PATTERNS:
        text = pattern.sub(repl, text)
    # And every current keyring value, exactly — the shape patterns above
    # miss a secret with no recognisable shape (owner rule 2026-10-14).
    from okuro.keyring.redact import redact_text_loaded

    return redact_text_loaded(text)


_PASSTHROUGH = (int, float, bool, type(None))


def _mask_arg(value):
    """Mask one ``%``-arg, keeping its type unless it actually carried a secret.

    An ``int`` stays an ``int`` so ``%d`` still formats; any other object is
    compared through ``str()`` and replaced only when masking changed it, so a
    ``%r`` of a harmless object is untouched.
    """
    if isinstance(value, _PASSTHROUGH):
        return value
    try:
        s = value if isinstance(value, str) else str(value)
    except Exception:  # noqa: BLE001 — a broken __str__ must not kill logging
        return value
    masked = redact(s)
    return value if masked == s else masked


def _mask_record(record: logging.LogRecord) -> logging.LogRecord:
    if isinstance(record.msg, str):
        record.msg = redact(record.msg)
    args = record.args
    if isinstance(args, tuple):
        record.args = tuple(_mask_arg(a) for a in args)
    elif isinstance(args, dict):
        record.args = {k: _mask_arg(v) for k, v in args.items()}
    if record.exc_info and record.exc_info[0] is not None and not record.exc_text:
        record.exc_text = redact("".join(traceback.format_exception(*record.exc_info)).rstrip("\n"))
    if record.stack_info:
        record.stack_info = redact(record.stack_info)
    return record


_INSTALLED_ATTR = "_okuro_redacting"


def install() -> None:
    """Wrap the process's LogRecord factory once. Idempotent; safe at import."""
    current = logging.getLogRecordFactory()
    if getattr(current, _INSTALLED_ATTR, False):
        return

    def factory(*args, **kwargs):
        record = current(*args, **kwargs)
        try:
            return _mask_record(record)
        except Exception:  # noqa: BLE001 — masking must never drop a record
            return record

    setattr(factory, _INSTALLED_ATTR, True)
    logging.setLogRecordFactory(factory)
