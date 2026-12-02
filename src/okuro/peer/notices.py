# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: peer.notices — the ONE notice registry (contract r2 G3): each
#   privacy notice okuro shows a person, with the States abroad, the
#   guarantee and the recipients its text must name (nFADP Art. 19), who
#   approved which text version, and the enforced pause on sending an
#   unapproved text to a real person.
# index: STATES_ABROAD | GUARANTEE | PROVIDERS | CONTROLLER | Approval |
#   SELFFORM_APPROVAL | Notice | NOTICES | providers_text | NoController |
#   controller_text | consent_versions | NoticePaused | NoticeLanguage | require_sendable |
#   notice_state | notices
# AGENT_HEADER_END -->
"""Privacy notices: what each one must say, and whether it may be sent.

ONE REGISTRY (r2 FINAL §6 class fix). The per-person self-form, the blank
self-form, the v1 survey and — in phase 2 — the record notice each have an
entry here. The recipients and the controller line live here once: the
self-form's catalogue carries ``{providers}`` and ``{controller}``
placeholders that ``providers_text`` / ``controller_text`` fill, and the
catalogue's digest covers the filled text, so changing a provider or the
controller wording is a new notice version (tests/peer/test_selfform_i18n.py).
The States and the guarantee are written out in the approved text itself
(review d5204cc4 §3, word for word); tests/peer/test_selfform_i18n.py holds
that text to ``STATES_ABROAD`` and ``GUARANTEE``.

AN APPROVAL IS OF A TEXT. ``Approval.versions`` names the exact consent
versions approved. A form is sendable to a real person only when EVERY
consent text it carries (notice + access consent) is one of them, so a new
text version is paused again until its own approval is recorded here, and a
language whose catalogue still carries an older draft stays refused
(409 ``notice_language``).

THE PAUSE (owner ruling N5, lead ruling D-B2-2). While a notice is not
approved, no instrument carrying it is issued to a real person (409
``notice_paused``). Paused today: the blank self-form, the v1 magic link, the
v1 offline survey and the v1 blank survey. A synthetic dry-run person is
exempt; a blank form has no person, so it is refused. Imports stay open — a
file answered against an older notice is still the person's own answer.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

# Where the AI providers process text (ISO 3166 codes): the contracting party
# for users in CH is an Irish company, processing runs in the USA (review
# d5204cc4 §2.3, measured 2026-11-28).
STATES_ABROAD: tuple[str, ...] = ("IE", "US")
# The Art. 19(4) guarantee per State (review d5204cc4 §2.5).
GUARANTEE: str | None = (
    "Ireland: adequate level of data protection (Swiss Federal Council, DPO Annex 1); "
    "USA: the providers' standard contractual clauses, for Google LLC also the "
    "Swiss-U.S. Data Privacy Framework")
# The recipients (Art. 19(2)(c)): the AI providers the notice names. A
# provider whose no-training setting is not confirmed must come off this list
# (review §3) — and that is a new notice version.
PROVIDERS: tuple[str, ...] = ("Anthropic", "OpenAI", "Google")
# Who is responsible (Art. 19(2)(a)): review d5204cc4 §1.4 option A — the
# sender as a private person, by owner decision 2026-11-29. Per language the
# approved text exists in; {sender} is filled per form.
CONTROLLER: dict[str, str] = {
    "en": "{sender}, as a private person",
    "de": "{sender}, als Privatperson",
}

Status = Literal["draft_lawyer", "approved"]


@dataclass(frozen=True)
class Approval:
    """Who approved which consent texts, on what basis, and what is still owed."""

    decided_on: str
    by: str
    basis: str
    versions: tuple[str, ...]
    pending: str


# The owner's approval of the self-form texts (owner decision 2026-11-29,
# okuro memory d25297aa): the per-person form only, in the two languages the
# reviewed text exists in. Moved from selfform-2026-11-29 to -29b when the
# German wording was re-translated for meaning under the owner's translation
# rule of the same day (okuro memory 301ffd35): the English text and every
# legal element are the approved ones. The owner then read the re-translated
# German sentences of translation review 574f78a9 and approved them as shown
# (2026-11-29, okuro memory e9692d64), so the -29b versions are approved texts
# he has read; only the lawyer's review is still owed.
SELFFORM_APPROVAL = Approval(
    decided_on="2026-11-29",
    by="owner",
    basis=("agentic legal review d5204cc4 (2026-11-28; research, not legal advice): "
           "§3.1/§3.2/§3.3 text plus the owner's sentence on his employer's AI tools, "
           "§2.5 values, §1.4 option A; German wording re-translated for meaning "
           "under the owner's rule of 2026-11-29 (translation review 574f78a9), "
           "legal content and English text unchanged; the owner read the "
           "re-translated German on 2026-11-29 and answered \"Approve as shown\""),
    versions=("selfform-2026-11-29b", "selfform-access-2026-11-29b"),
    pending="a Swiss data-protection lawyer reviews the text later (review §6.4)",
)


@dataclass(frozen=True)
class Notice:
    key: str
    instrument: str
    status: Status
    states_abroad: tuple[str, ...] = STATES_ABROAD
    guarantee: str | None = GUARANTEE
    approval: Approval | None = None

    def __post_init__(self) -> None:
        if (self.status == "approved") != (self.approval is not None):
            raise ValueError(f"notice {self.key!r}: status 'approved' needs an Approval "
                             "record, and an Approval needs status 'approved'")


NOTICES: dict[str, Notice] = {
    "selfform": Notice("selfform", "the per-person self-service profile form", "approved",
                       approval=SELFFORM_APPROVAL),
    # Same texts, a different instrument: one file for many people, each
    # creating a person on import. The review covered the per-person form only.
    "selfform_blank": Notice("selfform_blank", "the blank self-service profile form",
                             "draft_lawyer"),
    "survey_v1": Notice("survey_v1", "the v1 survey (link, offline file, blank file)",
                        "draft_lawyer"),
    "record": Notice("record", "the record notice (phase 2)", "draft_lawyer"),
}

_SELFFORM_KEYS = frozenset({"selfform", "selfform_blank"})


def providers_text() -> str:
    """``{providers}``: the recipients, as the notice names them."""
    return ", ".join(PROVIDERS)


class NoController(ValueError):
    """The notice cannot say who is responsible in this language: the
    approved controller line does not exist in it (→ 409, detail ``{code:
    no_controller, message, lang}``). A ValueError on purpose: as a
    LookupError it read as 404 "not found" (review aeb98e19 m2)."""

    status_code = 409
    code = "no_controller"

    def __init__(self, lang: str):
        from okuro.peer.profile_v2.selfform_i18n import CATALOGUES

        named = [getattr(CATALOGUES.get(k), "label", "") or k for k in CONTROLLER]
        message = (
            f"The form cannot be made in this language ({lang}): its privacy notice "
            "has no line yet that says who is responsible. That line exists in "
            f"{' and '.join(named) or 'no language yet'}: send the form in one of those.")
        super().__init__(message)
        self.detail: dict[str, Any] = {"code": self.code, "message": message, "lang": lang}


def controller_text(lang: str) -> str:
    """``{controller}`` in ``lang`` (still carrying ``{sender}``). NoController
    (409) for a language the approved text does not exist in."""
    try:
        return CONTROLLER[lang]
    except KeyError:
        raise NoController(lang) from None


def _versions(key: str) -> tuple[str | None, tuple[str, ...]]:
    if key in _SELFFORM_KEYS:
        from okuro.peer.profile_v2.selfform_i18n import (
            SELFFORM_NOTICE_VERSION, SELFFORM_NOTICE_VERSIONS)

        return SELFFORM_NOTICE_VERSION, SELFFORM_NOTICE_VERSIONS
    if key == "survey_v1":
        from okuro.peer.survey_i18n import KNOWN_NOTICE_VERSIONS, NOTICE_VERSION

        return NOTICE_VERSION, KNOWN_NOTICE_VERSIONS
    return None, ()


def consent_versions(key: str) -> tuple[str, ...]:
    """Every consent version ``key``'s instruments have carried (notice and,
    for the self-form, the access consent)."""
    _current, known = _versions(key)
    if key in _SELFFORM_KEYS:
        from okuro.peer.profile_v2.selfform_i18n import ACCESS_CONSENT_VERSIONS

        return tuple(known) + tuple(ACCESS_CONSENT_VERSIONS)
    return tuple(known)


def _served(key: str, lang: str | None) -> tuple[str | None, tuple[str, ...]]:
    """(the language a form in ``lang`` is served in, the consent versions it
    carries). The self-form's catalogue falls back (de-CH → de, unknown → en),
    so the gate judges the text the person will read, not the code asked."""
    if key in _SELFFORM_KEYS:
        from okuro.peer.profile_v2.selfform_i18n import catalogue

        cat = catalogue(lang)
        return cat.lang, (cat.notice_version, cat.access_consent_version)
    version, _known = _versions(key)
    return lang, ((version,) if version else ())


def _approved_languages(key: str) -> list[str]:
    """The self-form languages whose texts the approval covers, by endonym."""
    n = NOTICES[key]
    if n.approval is None or key not in _SELFFORM_KEYS:
        return []
    from okuro.peer.profile_v2.selfform_i18n import CATALOGUES

    return [getattr(c, "label", "") or c.lang for c in CATALOGUES.values()
            if c.notice_version in n.approval.versions
            and c.access_consent_version in n.approval.versions]


class NoticePaused(ValueError):
    """Issuing an instrument whose notice is not approved, to a real person
    (→ 409, detail ``{code: notice_paused, message, notice}``)."""

    status_code = 409
    code = "notice_paused"

    def __init__(self, key: str, message: str | None = None):
        n = NOTICES[key]
        message = message or (
            f"Paused: {n.instrument} is not sent to real persons until its privacy "
            "notice is approved (it must name the States abroad and the guarantee). "
            "Dry-run persons tagged synthetic are exempt; returned files can still "
            "be imported.")
        super().__init__(message)
        self.detail: dict[str, Any] = {"code": self.code, "message": message, "notice": key}


class NoticeLanguage(NoticePaused):
    """The notice is approved, but not the text a form in this language
    carries (→ 409, detail ``{code: notice_language, message, notice, lang}``)."""

    code = "notice_language"

    def __init__(self, key: str, lang: str | None):
        approved = _approved_languages(key)
        message = (
            f"Paused in this language ({lang}): its privacy notice is still an "
            f"unreviewed draft. The approved notice exists in "
            f"{' and '.join(approved) or 'no language yet'}: send the form in one of "
            "those. Dry-run persons tagged synthetic are exempt; returned files can "
            "still be imported.")
        super().__init__(key, message)
        self.detail["lang"] = lang


def require_sendable(key: str, person_id: str | None, lang: str | None = None) -> None:
    """Raise NoticePaused unless every consent text a form of ``key`` in
    ``lang`` carries is approved, or the recipient is a synthetic dry-run
    person. ``person_id`` None = a blank form for anyone, never exempt."""
    n = NOTICES[key]
    served, carried = _served(key, lang)
    if n.approval is not None and all(v in n.approval.versions for v in carried):
        return
    if person_id:
        from okuro.peer.scope import scope

        try:
            if scope(person_id) == "synthetic":
                return
        except LookupError:
            pass        # the route reports the missing person itself
    if n.approval is not None:
        raise NoticeLanguage(key, served)
    raise NoticePaused(key)


def notice_state(key: str) -> dict[str, Any]:
    n = NOTICES[key]
    version, _known = _versions(key)
    sendable = n.status == "approved"
    return {"key": key, "version": version, "status": n.status,
            "states_abroad": list(n.states_abroad), "guarantee": n.guarantee,
            "sendable_to_real_persons": sendable,
            "reason": None if sendable else "draft — not yet approved for real persons"}


def notices() -> list[dict[str, Any]]:
    """Every notice, for GET /api/people-ng/notices."""
    return [notice_state(k) for k in NOTICES]


__all__ = ["CONTROLLER", "GUARANTEE", "NOTICES", "PROVIDERS", "SELFFORM_APPROVAL",
           "STATES_ABROAD", "Approval", "NoController", "Notice", "NoticeLanguage", "NoticePaused",
           "consent_versions", "controller_text", "notice_state", "notices",
           "providers_text", "require_sendable"]
