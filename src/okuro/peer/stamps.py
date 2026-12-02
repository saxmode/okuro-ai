# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: peer.stamps — the PEOPLE-NG time rule, once: a timestamp is stored
#   as the database's 'YYYY-MM-DD HH:MM:SS' UTC and answered as ISO 8601 UTC
#   with Z (frozen shapes 7552de1b §5); a DATE stays the 10-char
#   'YYYY-MM-DD' both ways (lead ruling: a calendar day is no instant).
# index: DB_FMT | now_db | iso_z | db_stamp
# AGENT_HEADER_END -->
"""Timestamps for the PEOPLE-NG phase-1 tables and responses.

The store keeps ``datetime('now')``'s format so SQL comparisons and
``ORDER BY`` stay lexical; every NEW response field says ``…Z``. Input from
the owner (an activity date, a follow-up due date) is parsed here and
nowhere else: an aware time is converted to UTC, a naive time is taken as
UTC, and a DATE-ONLY value stays the date the owner picked — stored and
answered as 'YYYY-MM-DD', never midnight UTC (a viewer west of UTC would see
the day before). A date sorts before the timestamps of its own day by
prefix, so ORDER BY and cursor comparisons stay consistent; a query that
must compare a date with a time compares on date().
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

DB_FMT = "%Y-%m-%d %H:%M:%S"
_DATE_ONLY = re.compile(r"\d{4}-\d{2}-\d{2}")


def now_db() -> str:
    return datetime.now(timezone.utc).strftime(DB_FMT)


def iso_z(db_ts: Any) -> str | None:
    """'YYYY-MM-DD HH:MM:SS' (or an ISO string) → 'YYYY-MM-DDTHH:MM:SSZ'; a
    stored date stays 'YYYY-MM-DD'."""
    if not db_ts:
        return None
    text = str(db_ts).strip()
    if _DATE_ONLY.fullmatch(text):
        return text
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def db_stamp(value: Any, *, field: str = "date") -> str:
    """An owner-entered date or time → the stored form: 'YYYY-MM-DD' for a
    date, 'YYYY-MM-DD HH:MM:SS' UTC for a time. ValueError (→ 400) for
    anything that is not an ISO 8601 date or date-time."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be an ISO 8601 date or date-time.")
    raw = value.strip().replace("Z", "+00:00")
    if _DATE_ONLY.fullmatch(raw):
        try:
            day = datetime.strptime(raw, "%Y-%m-%d")
        except ValueError:
            raise ValueError(f"{field}: {value!r} is not a calendar date.") from None
        if day.year < 1900:
            raise ValueError(f"{field}: {value!r} is out of range.")
        return raw                                    # the calendar day, as picked
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        raise ValueError(f"{field}: {value!r} is not an ISO 8601 date or date-time.") from None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    if dt.year < 1900:
        raise ValueError(f"{field}: {value!r} is out of range.")
    return dt.strftime(DB_FMT)


__all__ = ["DB_FMT", "db_stamp", "iso_z", "now_db"]
