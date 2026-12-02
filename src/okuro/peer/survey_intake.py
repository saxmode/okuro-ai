# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: What an incoming people survey must carry besides its answers — the
#   consent record and the fill times — and where both are stored.
# index:
#   OFFLINE_ONLY_TOKEN_PREFIXES | token_instrument | offline_only_sql
#   class ConsentMissing
#   def require_consent
#   def to_db_timestamp
#   def fill_times
#   def resolve_sender
#   POSSIBLE_DUPLICATE_TAG | resolve_blank_identity | create_blank_person
#   def record_offline_intake
# AGENT_HEADER_END -->
"""Consent and fill time for people surveys, shared by every import path.

Both transports show a privacy notice before the first question (who asks,
why, what is kept, for how long, how to see, correct or delete it). The
respondent's agreement travels back with the answers as::

    {"agreed": true, "notice_version": "2026-09-22",
     "given_at": "<ISO 8601>", "lang": "de", "sender": "<name shown>"}

An import without it is refused — ``require_consent`` raises, and the API
turns that into a 400. There is no override: the notice is what makes the
collection lawful, and a file without the record cannot show it was seen.
Each instrument has its OWN notice and passes its own known versions
(``known=``): a v1 survey file citing the self-form's notice is refused, and
the other way round. There is no default, so no caller can forget to choose.

Timestamps come from the respondent's device. Its clock may be off, but the
offset cancels in ``answered_at - started_at``, which is the number P3.1's
"under four minutes" is stated in. Anything unparseable, in the future, or
out of order is dropped to None — never repaired into a plausible value.

OFFLINE-ONLY ROWS. ``person_questionnaires`` holds more than magic-link
surveys: blind-check runs (``blindcheck-``), self-form rows (``selfform-``),
offline survey intakes (``offline-``) and the owner's surveys ABOUT a person
(``aboutform-``, peer.survey_about — never the person's own answers) mark
their kind by token prefix.
Their token never leaves the server — the files carry the row id — and the
PUBLIC ``/api/q/{token}`` route must never serve or accept them. Every
reader takes the prefixes from ``OFFLINE_ONLY_TOKEN_PREFIXES``: a reader
with its own deny-list is how a new prefix became publicly servable.
"""

from __future__ import annotations

import json
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

_DB_FMT = "%Y-%m-%d %H:%M:%S"

# Rows whose token is never servable on the public /api/q route.
OFFLINE_ONLY_TOKEN_PREFIXES: tuple[str, ...] = ("blindcheck-", "selfform-", "offline-",
                                                 "aboutform-")
# What each prefix's row is. A magic-link token (no prefix) is a v1 survey;
# an offline intake is a v1 survey filled from a file; a survey ABOUT a
# person is the owner's, never classed as the person's own survey.
_INSTRUMENT_BY_PREFIX: dict[str, str] = {
    "blindcheck-": "blind_check", "selfform-": "selfform", "offline-": "survey",
    "aboutform-": "survey_about",
}
_OFFLINE_INTAKE_PREFIX = "offline-"


def token_instrument(token: Any) -> str:
    """``survey`` | ``selfform`` | ``blind_check`` | ``survey_about`` for a
    questionnaire token."""
    text = str(token or "")
    for prefix in OFFLINE_ONLY_TOKEN_PREFIXES:
        if text.startswith(prefix):
            return _INSTRUMENT_BY_PREFIX[prefix]
    return "survey"


def offline_only_sql(column: str = "token") -> tuple[str, tuple[str, ...]]:
    """``(sql, params)`` that is true only for a row the public route may serve.

    ``column`` is a trusted identifier (a literal at the call site), never
    input. The prefixes contain no LIKE wildcard.
    """
    clause = " AND ".join(f"{column} NOT LIKE ?" for _ in OFFLINE_ONLY_TOKEN_PREFIXES)
    return f"({clause})", tuple(f"{p}%" for p in OFFLINE_ONLY_TOKEN_PREFIXES)


class ConsentMissing(ValueError):
    """The survey carries no valid agreement to the privacy notice."""


def to_db_timestamp(value: Any) -> str | None:
    """ISO 8601 from a browser -> 'YYYY-MM-DD HH:MM:SS' UTC, or None.

    The format matches datetime('now'), which is what questionnaire_timings
    parses. Rejects anything more than a day in the future (a broken clock,
    not a respondent) and anything before 2020.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    dt = dt.astimezone(timezone.utc)
    now = datetime.now(timezone.utc)
    if dt > now + timedelta(days=1) or dt.year < 2020:
        return None
    return dt.strftime(_DB_FMT)


def require_consent(raw: Any, *, known: tuple[str, ...]) -> dict[str, Any]:
    """Return the normalised consent record, or raise ConsentMissing.

    ``known`` is the instrument's own notice versions — the v1 survey and
    the blind check pass ``survey_i18n.KNOWN_NOTICE_VERSIONS``, the self-form
    ``selfform.SELFFORM_NOTICE_VERSIONS``.
    """
    if not isinstance(known, tuple) or not known:
        raise TypeError("require_consent needs the instrument's known notice versions")
    if not isinstance(raw, dict):
        raise ConsentMissing(
            "no consent record: the respondent never agreed to the privacy "
            "notice, so these answers cannot be imported"
        )
    if raw.get("agreed") is not True:
        raise ConsentMissing("the consent record does not say the respondent agreed")
    version = str(raw.get("notice_version") or "")
    if version not in known:
        raise ConsentMissing(
            f"unknown privacy-notice version {version!r}; known: "
            f"{', '.join(known)}"
        )
    given_at = to_db_timestamp(raw.get("given_at"))
    if not given_at:
        raise ConsentMissing("the consent record has no valid given_at time")
    sender = str(raw.get("sender") or "").strip()[:120] or None
    lang = str(raw.get("lang") or "").strip()[:8] or None
    return {"given_at": given_at, "notice_version": version,
            "sender": sender, "lang": lang}


def fill_times(started_at: Any, answered_at: Any) -> tuple[str | None, str | None]:
    """Both ends of a fill, normalised; (None, None) when they contradict."""
    start, end = to_db_timestamp(started_at), to_db_timestamp(answered_at)
    if start and end and start > end:
        return None, None
    return start, end


def resolve_sender(sender: str | None) -> str:
    """The name the notice shows: the per-survey choice, else the owner.

    Raises ValueError when neither exists — a notice that cannot say who is
    asking is not a notice.
    """
    chosen = (sender or "").strip()
    if chosen:
        return chosen[:120]
    from okuro.yu.profile import owner_display_name

    owner = owner_display_name("").strip()
    if owner:
        return owner[:120]
    raise ValueError(
        "a survey needs a named sender: pass sender=, or set your name in the "
        "profile (identity.name)"
    )


POSSIBLE_DUPLICATE_TAG = "possible-duplicate"


class BlankIdentityTaken(ValueError):
    """The id a blank response resolved to was created since (→ 409)."""

    status_code = 409


def resolve_blank_identity(db: Any, display_name: str, email: str | None) -> dict[str, Any]:
    """Who a blank (self-identifying) response is — the ONE rule every blank
    import uses (v1 offline survey, self-form). Reads only.

    Never overwrites someone by name (PA1.3, owner decision 266397ab):
      * ``email`` — an ACTIVE person's contact email matches, case-insensitive:
        the only identity a blank form can carry (typed by the respondent, so
        unverified);
      * ``new`` — the slug of the name is free;
      * ``possible_duplicate`` — the slug is taken: the next free
        ``<slug>-N``, flagged for review (``duplicate_of`` = the taken id).

    Returns ``{person_id, match, duplicate_of}``.
    """
    from okuro.peer.persons import _slugify, find_person_by_email

    wanted = (email or "").strip()
    pid = find_person_by_email(wanted) if wanted else None
    if pid:
        return {"person_id": pid, "match": "email", "duplicate_of": None}
    base = _slugify(display_name) or "respondent"
    if not db.fetchone("SELECT 1 FROM persons WHERE id = ?", (base,)):
        return {"person_id": base, "match": "new", "duplicate_of": None}
    n = 2
    while db.fetchone("SELECT 1 FROM persons WHERE id = ?", (f"{base}-{n}",)):
        n += 1
    return {"person_id": f"{base}-{n}", "match": "possible_duplicate", "duplicate_of": base}


def create_blank_person(
    identity: dict[str, Any],
    display_name: str,
    *,
    source: str,
    role: str | None = None,
    contact: dict[str, str] | None = None,
) -> None:
    """Create the person :func:`resolve_blank_identity` named (``new`` or
    ``possible_duplicate``), tag and review note included.

    ``source`` completes "imported from <source>" in the note. person_add is
    insert-only, so a person created since the resolution is never
    overwritten (:class:`BlankIdentityTaken`).
    """
    from datetime import date

    from okuro.peer.persons import PersonExists, person_add

    if identity["match"] == "email":
        raise ValueError("an email match is an existing person; nothing to create")
    pid, dup = identity["person_id"], identity["duplicate_of"]
    try:
        # The person themselves, through a blank file: their own record
        # (the owner-field rule lets it through; the survey trigger files
        # its todo at priority 2).
        person_add(
            display_name, role=role, person_id=pid, contact=contact or None,
            origin="self:blank-import",
            tags=[POSSIBLE_DUPLICATE_TAG] if dup else None,
            notes=(
                f"Possible duplicate of {dup}: same name, imported from {source} on "
                f"{date.today().isoformat()}. Review, and merge (person_merge) if it is "
                "the same person."
                if dup else None
            ),
        )
    except PersonExists:
        raise BlankIdentityTaken(f"{pid} was created meanwhile; import the file again") from None


def record_offline_intake(
    person_id: str,
    *,
    consent: dict[str, Any],
    started_at: str | None,
    answered_at: str | None,
    survey: dict[str, Any],
) -> str:
    """Store an offline survey as a person_questionnaires row; return its id.

    The row carries the consent record and the fill times, so an offline
    survey is measured by the same reader (questionnaire_timings) as a
    /q/{token} one. sent_at stays NULL: nobody knows when the file was sent.
    """
    from okuro.db import get_db

    qid = secrets.token_hex(6)
    get_db().execute(
        """INSERT INTO person_questionnaires (
               id, person_id, token, questions, responses, status,
               sent_at, started_at, answered_at, applied_at, lang,
               sender, consent_at, notice_version
           ) VALUES (?, ?, ?, '[]', ?, 'applied', NULL, ?, ?, datetime('now'), ?, ?, ?, ?)""",
        (qid, person_id, f"{_OFFLINE_INTAKE_PREFIX}{secrets.token_hex(16)}",
         json.dumps({"survey": survey}), started_at, answered_at,
         consent.get("lang"), consent.get("sender"),
         consent["given_at"], consent["notice_version"]),
    )
    return qid


__all__ = [
    "OFFLINE_ONLY_TOKEN_PREFIXES",
    "token_instrument",
    "offline_only_sql",
    "ConsentMissing",
    "require_consent",
    "to_db_timestamp",
    "fill_times",
    "resolve_sender",
    "POSSIBLE_DUPLICATE_TAG",
    "BlankIdentityTaken",
    "resolve_blank_identity",
    "create_blank_person",
    "record_offline_intake",
]
