# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Readable API errors: a plain sentence for the owner (what failed,
#          in plain words) with the raw exception folded into `details` —
#          instead of `HTTPException(detail=str(exc))`. The web client shows
#          `message` and folds `details` (lib/error-toast.tsx).
# index: def plain_error
# AGENT_HEADER_END -->
"""``raise plain_error(400, "Couldn't start this: a setting is not valid.", exc)``.

Response body: ``{"detail": {"message": "<plain sentence>", "details": "<raw>"}}``.
tests/notify/test_lint.py keeps ``detail=str(exc)`` from coming back.
"""

from __future__ import annotations

from typing import Optional


def plain_error(status: int, message: str, exc: Optional[BaseException | str] = None, *,
                with_reason: bool = False):
    """An HTTPException whose detail is ``{message, details}``. ``with_reason``
    appends the first clause of the exception when okuro's own code raised it
    as a sentence ("flux needs a picture"), so the reason is not hidden."""
    from fastapi import HTTPException

    from .vocab import plain

    raw = "" if exc is None else str(exc)
    msg = message
    if with_reason and raw:
        first = raw.split(" — ", 1)[0].strip().rstrip(".")
        if first and len(first) <= 120:
            msg = f"{message.rstrip('.')}: {first}."
    return HTTPException(status_code=status, detail={"message": plain(msg), "details": raw})


__all__ = ["plain_error"]
