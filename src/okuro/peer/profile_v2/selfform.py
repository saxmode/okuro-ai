# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: peer.profile_v2.selfform — the self-service profile form (build
#   contract r2 §2): the form definition the offline page renders, the
#   language guard, the notice versions, and the per-person row issue.
# index: constants (versions + LANGUAGE_CHOICES re-exported from selfform_i18n) |
#   SelfformRefused | BadContact | contact_for | BadResponsible | responsible_for |
#   CatalogueIncomplete | catalogue |
#   languages | require_selfform_language | sides_for | form | issue_form |
#   blank_form | load_row
# AGENT_HEADER_END -->
"""The self-service form: a contact states their own communication profile.

ONE DEFINITION. ``form()`` is the only description of the page: steps,
options, poles, samples, the 1–5 scale, the cross-rules. The renderer
(``selfform_html``, F2) draws it and the importer (``selfform_import``)
accepts what it produces; neither restates a key or a value. Keys and value
keys come from the registry and are iterated generically; only labels and
samples come from the catalogue (``selfform_i18n``, F2), and value keys are
never translated.

NO PREFILL (contract r2 B3). A file holds no prior value of anyone: no name
(per-person files greet generically), no stored value, no owner view. The
owner compares old → new in the import's dry-run, where it is needed.

WHERE A FORM LIVES. A per-person form is one ``person_questionnaires`` row,
token ``selfform-<hex>``, issued at download with an ``expires_at`` 90 days
out. The FILE carries the row id (``sf-<hex>``), never the token — the
public ``/api/q`` route refuses the prefix anyway (survey_intake
``OFFLINE_ONLY_TOKEN_PREFIXES``). A blank form has no row at download: one
file goes to many people, so the row is created at import and a response
is told apart by the ``response_id`` the page generates (contract r2 B1).

SIDES. Which pole's card is on the left is randomised per item, seeded per
file, against primacy. The seed and the sides travel in the payload; the
stored value is always the pole value.

THE CONTACT. The notice names an email address to write to (``{contact}``,
review d5204cc4 §3). It is given per download and goes into the file's
notice text ONLY: not into the row, the form's own fields or the payload.

THE RESPONSIBLE LINE. ``{sender}`` is the owner's name (it appears in many
sentences); the notice's "Responsible:" line (``{controller}``) may name more
— "<name>, <role>, <company>" — given per download as ``responsible``
(lead ruling 2026-11-29; the dialog pre-fills it from peer.sender.owner_sender).
It too goes into the notice text only. Without it the line names the sender.
"""

from __future__ import annotations

import random
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from okuro.peer.profile_v2 import registry as R
# ONE definition each, next to the texts they version (selfform_i18n, F2):
# the consent versions, their digests and the language picker. Re-exported
# here for the importer and the routes. selfform_i18n imports only the
# registry, so this is no cycle.
from okuro.peer.profile_v2.selfform_i18n import (  # noqa: F401 — re-exported
    ACCESS_CONSENT_VERSION,
    ACCESS_CONSENT_VERSIONS,
    LANGUAGE_CHOICES,
    SELFFORM_NOTICE_VERSION,
    SELFFORM_NOTICE_VERSIONS,
    access_consent_digest,
    filled,
    notice_digest,
)

FORM_KIND = "okuro.profile.selfform.form"
PAYLOAD_KIND = "okuro.profile.selfform"
FORM_VERSION = 1
PAYLOAD_VERSIONS: tuple[int, ...] = (1,)

# One email rule for the self-form: the contact the notice names, and the
# address a respondent types on a blank form (selfform_import).
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
CONTACT_MAX = 254               # RFC 5321 path limit

TOKEN_PREFIX = "selfform-"     # one of survey_intake.OFFLINE_ONLY_TOKEN_PREFIXES
ROW_PREFIX = "sf-"
EXPIRES_DAYS = 90

# Core 7 first, then "Want to fine-tune? 7 more" (critique §3). A registry
# key in neither list joins the optional tier, so a new slider is asked,
# never silently dropped.
CORE_ORDER: tuple[str, ...] = (
    "start_with", "depth", "shape", "pace", "numbers", "decisions", "vocabulary")
OPTIONAL_ORDER: tuple[str, ...] = (
    "focus", "reasoning", "altitude", "evidence", "certainty", "framing", "visuals")
# Practical block order (contract r2 M3): the language is known before the
# address form is asked for it.
PRACTICAL_ORDER: tuple[str, ...] = (
    "language", "address_form", "length", "formats", "access_needs")
_PRACTICAL_VALUES: dict[str, tuple[str, ...]] = {
    "language": R.LANGUAGE_COMFORT_VALUES,
    "address_form": R.ADDRESS_FORM_VALUES,
    "length": R.LENGTH_VALUES,
    "formats": R.FORMATS,
    "access_needs": R.ACCESS_NEED_VALUES,
}
# Branching, two taps (Malhotra, Krosnick & Thomas 2009): a card, then how
# much. "Either is fine" is 3; "Not sure — skip" is no value at all.
SCALE: dict[str, Any] = {"low": {"clearly": 1, "a_bit": 2}, "either": 3,
                         "high": {"a_bit": 4, "clearly": 5}}
SIDES: tuple[str, ...] = ("low_left", "high_left")
# Formats are asked per container; "required" is not asked (contract r2 M10).
FORMAT_ANSWERS: tuple[str, ...] = ("preferred", "fine", "never")
# Cross-rules between access needs and formats — the page and the importer
# both apply exactly these.
CROSS_RULES: tuple[dict[str, str], ...] = (
    {"need": "audio_version", "container": "audio", "rule": "not_never"},
    {"need": "no_calls", "container": "call", "rule": "never"},
)


class SelfformRefused(ValueError):
    """A form cannot be issued or a file imported as asked (→ 400).

    Every refusal carries ``detail = {message, code}``: the API returns it as
    is (people_ng._call), so the UI tells refusals that share a status apart
    by ``code``, never by sniffing the wording. Subclasses set their own
    ``status_code`` and ``code``.
    """

    status_code = 400
    code = "refused"

    def __init__(self, message: str):
        super().__init__(message)
        self.detail: dict[str, Any] = {"message": message, "code": self.code}


class PersonInactive(SelfformRefused):
    """The person is merged or deleted; write to the active record."""

    code = "inactive_person"


class NoSender(SelfformRefused):
    """Nobody to name in the notice: no sender given, no owner name set."""

    code = "no_sender"


class BadContact(SelfformRefused):
    """No contact email, or not an address: the notice names one."""

    code = "contact"


class BadResponsible(SelfformRefused):
    """The Responsible line given is too long or carries braces."""

    code = "responsible"


RESPONSIBLE_MAX = 200


def responsible_for(responsible: str | None) -> str | None:
    """The per-form Responsible line, trimmed; None (or blank) = the line
    names the sender. The message never repeats the value."""
    value = responsible.strip() if isinstance(responsible, str) else ""
    if not value:
        return None
    # Braces are refused: the page fills {placeholders} in every sentence.
    if len(value) > RESPONSIBLE_MAX or "{" in value or "}" in value:
        raise BadResponsible(f"The Responsible line must be plain text of at most "
                             f"{RESPONSIBLE_MAX} characters: your name, role and company.")
    return value


def contact_for(contact: str | None) -> str:
    """The contact email the notice names, trimmed — or a coded refusal. The
    message never repeats the value (a refusal may be logged)."""
    value = contact.strip() if isinstance(contact, str) else ""
    if not value:
        raise BadContact("The form's privacy notice names a contact email: give the "
                         "address people write to about their answers.")
    # Braces are refused too: the page fills {placeholders} in every sentence.
    if len(value) > CONTACT_MAX or not EMAIL_RE.fullmatch(value) or "{" in value or "}" in value:
        raise BadContact("The contact is not an email address. Give one like "
                         "name@example.ch.")
    return value


def require_active(db, person_id: str) -> None:
    """relations.require_active_person, as a coded refusal."""
    from okuro.peer.relations import require_active_person

    try:
        require_active_person(db, person_id)
    except ValueError as exc:
        raise PersonInactive(str(exc)) from None


def sender_for(sender: str | None) -> str:
    """survey_intake.resolve_sender, as a coded refusal."""
    from okuro.peer.survey_intake import resolve_sender

    try:
        return resolve_sender(sender)
    except ValueError as exc:
        raise NoSender(str(exc)) from None


class CatalogueIncomplete(RuntimeError):
    """The catalogue lacks a label for a registry key — a bug, never a 4xx."""


# ── the catalogue (selfform_i18n, owned by F2) ───────────────────────────


def _catalogues() -> dict[str, Any]:
    from okuro.peer.profile_v2 import selfform_i18n

    return selfform_i18n.CATALOGUES


def catalogue(lang: str | None) -> Any:
    """The catalogue for ``lang`` — selfform_i18n's fallback rule (a regional
    tag to its language, an unknown code to English); the guard then judges
    the language served."""
    from okuro.peer.profile_v2 import selfform_i18n

    return selfform_i18n.catalogue(lang)


def languages() -> list[dict[str, Any]]:
    """What a language picker needs: code and whether a speaker checked it."""
    return [{"code": c.lang, "label": getattr(c, "label", None) or c.lang,
             "reviewed": bool(c.reviewed), "note": c.note or ""}
            for c in _catalogues().values()]


def require_selfform_language(lang: str | None, *, allow_unreviewed: bool = False) -> str:
    """Resolve ``lang``; refuse an unreviewed catalogue unless told to send it.

    The survey guard's rule (peer.survey_guard), on this catalogue's flag:
    fires at CREATION only, lenient under ``people.strict: false``.
    """
    from okuro.peer.flags import people_strict_enabled, warn_lenient
    from okuro.peer.survey_guard import UnreviewedLanguage

    cat = catalogue(lang)
    if cat.reviewed or allow_unreviewed:
        return cat.lang
    if not people_strict_enabled():
        warn_lenient("selfform.language", f"self-form handed out in unreviewed language {cat.lang!r}")
        return cat.lang
    reviewed = [k for k, c in _catalogues().items() if c.reviewed]
    raise UnreviewedLanguage(
        f"The {cat.lang!r} self-form has not been reviewed by anyone who speaks it, "
        "so its samples may no longer show the contrast each question measures. "
        f"Reviewed right now: {reviewed or ['(none)']}. Either have it reviewed "
        "(reviewed=True on the catalogue in peer/profile_v2/selfform_i18n.py), or "
        "pass allow_unreviewed=True to send it knowingly."
        + (f" Catalogue note: {cat.note}" if cat.note else "")
    )


# ── the form ─────────────────────────────────────────────────────────────


def slider_order() -> dict[str, list[str]]:
    """``{core: [...], optional: [...]}`` over the registry's keys."""
    keys = R.slider_keys()
    core = [k for k in CORE_ORDER if k in keys]
    optional = [k for k in OPTIONAL_ORDER if k in keys]
    optional += [k for k in keys if k not in core and k not in optional]
    return {"core": core, "optional": optional}


def practical_order() -> list[str]:
    keys = R.SELFFORM_PRACTICAL_KEYS
    return [k for k in PRACTICAL_ORDER if k in keys] + [
        k for k in keys if k not in PRACTICAL_ORDER]


def sides_for(seed: int) -> dict[str, str]:
    """``{slider: "low_left" | "high_left"}`` — deterministic in ``seed``."""
    rng = random.Random(int(seed))
    return {k: rng.choice(SIDES) for k in R.slider_keys()}


def _need(mapping: Any, key: str, where: str) -> Any:
    if not isinstance(mapping, dict) or key not in mapping:
        raise CatalogueIncomplete(f"self-form catalogue: {where} has no {key!r}")
    return mapping[key]


def _fill(value: Any, sender: str, contact: str | None = None) -> Any:
    """``{sender}`` (and ``{contact}``, when given) filled in every string.
    str.replace, never str.format: copy may contain other braces. Also used
    by peer.survey_about for one step, with no contact."""
    if isinstance(value, str):
        value = value.replace("{sender}", sender)
        return value.replace("{contact}", contact) if contact else value
    if isinstance(value, dict):
        return {k: _fill(v, sender, contact) for k, v in value.items()}
    if isinstance(value, list):
        return [_fill(v, sender, contact) for v in value]
    return value


def _practical_step(cat: Any, key: str) -> dict[str, Any]:
    spec = _need(cat.practical, key, f"{cat.lang}.practical")
    labels = _need(spec, "options", f"{cat.lang}.practical.{key}")
    step: dict[str, Any] = {
        "id": key, "kind": key,
        "title": _need(spec, "title", f"{cat.lang}.practical.{key}"),
        "hint": spec.get("hint") or "",
        "options": [{"value": v, "label": _need(labels, v, f"{cat.lang}.practical.{key}.options")}
                    for v in _PRACTICAL_VALUES[key]],
    }
    if spec.get("name"):
        step["name"] = spec["name"]
    if key == "language":
        step.update(max=R.LANGUAGE_MAX, lang_pattern=R.LANGUAGE_PATTERN.pattern,
                    choices=list(LANGUAGE_CHOICES))
    elif key == "address_form":
        step.update(address_words=dict(cat.address_words or {}),
                    lang_pattern=R.LANGUAGE_PATTERN.pattern)
    elif key == "formats":
        step.update(answers=list(FORMAT_ANSWERS))
    return step


def _slider_step(cat: Any, key: str, tier: str, side: str) -> dict[str, Any]:
    spec = _need(cat.sliders, key, f"{cat.lang}.sliders")
    where = f"{cat.lang}.sliders.{key}"
    poles = {}
    for pole, value in (("low", 1), ("high", 5)):
        p = _need(spec, pole, where)
        poles[pole] = {"value": value, "label": _need(p, "label", f"{where}.{pole}"),
                       "sample": _need(p, "sample", f"{where}.{pole}")}
        if p.get("chart"):     # visuals: [{label, value}], drawn as inline SVG
            poles[pole]["chart"] = p["chart"]
    step = {"id": key, "kind": "slider", "tier": tier, "group": R.slider_spec(key).group,
            "question": _need(spec, "question", where), "hint": spec.get("hint") or "",
            "poles": poles, "side": side}
    if spec.get("name"):
        step["name"] = spec["name"]
    return step


def form(
    lang: str | None,
    *,
    sender: str,
    contact: str | None = None,
    responsible: str | None = None,
    person_id: str | None = None,
    row_id: str | None = None,
    seed: int | None = None,
) -> dict[str, Any]:
    """The form definition for one file (contract r2 §2).

    ``row_id`` set = a per-person file (no identity step); None = blank.
    ``person_id`` only says which mode the caller means; it is never put in
    the form (a forwarded file must not name anyone). ``contact`` is the
    email the notice names; a notice that names one refuses without it.
    ``responsible`` is who the "Responsible:" line names (None = the
    sender). Pure:
    no DB, no guard — the issuing routes guard the language and the notice.
    """
    if not isinstance(sender, str) or not sender.strip():
        raise NoSender("a self-form needs a named sender: the notice says who is asking")
    if person_id is not None and not row_id:
        raise SelfformRefused("a per-person self-form needs its issued row id")
    sender = sender.strip()[:120]
    contact = contact_for(contact) if contact is not None else None
    responsible = responsible_for(responsible)
    cat = catalogue(lang)
    notice = filled(cat.notice, cat.lang, responsible)
    access = filled(cat.access_consent, cat.lang, responsible)
    if contact is None and ("{contact}" in notice or "{contact}" in access):
        contact_for(None)       # raises the coded refusal
    seed = secrets.randbelow(2**31) if seed is None else int(seed)
    sides = sides_for(seed)
    order = slider_order()

    steps: list[dict[str, Any]] = [{"id": "notice", "kind": "notice"}]
    if not row_id:
        steps.append({"id": "identity", "kind": "identity"})
    steps += [_practical_step(cat, k) for k in practical_order()]
    steps += [_slider_step(cat, k, "core", sides[k]) for k in order["core"]]
    if order["optional"]:
        steps.append({"id": "fine_tune", "kind": "fine_tune"})
        steps += [_slider_step(cat, k, "optional", sides[k]) for k in order["optional"]]
    recap = {}
    for k in R.slider_keys():
        texts = _need(cat.recap, k, f"{cat.lang}.recap")
        recap[k] = {v: _need(texts, v, f"{cat.lang}.recap.{k}") for v in R.INSTRUCTION_VALUES}
        if texts.get("3"):     # the "Either is fine" line, when the catalogue has one
            recap[k]["3"] = texts["3"]
    steps.append({"id": "recap", "kind": "recap", "recap": recap})
    steps.append({"id": "export", "kind": "export"})

    out = {
        "kind": FORM_KIND,
        "version": FORM_VERSION,
        "lang": cat.lang,
        "reviewed": bool(cat.reviewed),
        "sender": sender,
        "row_id": row_id or None,
        "blank": not row_id,
        "seed": seed,
        "sides": sides,
        "scale": SCALE,
        "notice": {"text": notice, "version": cat.notice_version},
        "access_consent": {"text": access, "version": cat.access_consent_version},
        "ui": dict(cat.ui or {}),
        "scenario": cat.scenario,
        "order": order,
        "rules": {"cross": [dict(r) for r in CROSS_RULES]},
        "steps": steps,
    }
    return _fill(out, sender, contact)


# ── issuing ──────────────────────────────────────────────────────────────


def _db_time(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def issue_form(
    person_id: str,
    *,
    lang: str | None,
    sender: str | None,
    contact: str | None = None,
    responsible: str | None = None,
    allow_unreviewed: bool = False,
) -> dict[str, Any]:
    """Issue a per-person form: guard, store its row, return ``{row_id,
    lang, expires_at, form}``. LookupError for a missing person; ValueError
    for an inactive one, an unreviewed language, no sender or no contact.
    The contact is required; it and the Responsible line go into the file
    only, never the row."""
    import json

    from okuro.db import get_db

    db = get_db()
    if not db.fetchone("SELECT id FROM persons WHERE id = ?", (person_id,)):
        raise LookupError(f"Person not found: {person_id}")
    require_active(db, person_id)
    lang = require_selfform_language(lang, allow_unreviewed=allow_unreviewed)
    sender = sender_for(sender)
    contact = contact_for(contact)
    responsible = responsible_for(responsible)
    seed = secrets.randbelow(2**31)
    row_id = f"{ROW_PREFIX}{secrets.token_hex(8)}"
    expires_at = _db_time(datetime.now(timezone.utc) + timedelta(days=EXPIRES_DAYS))
    built = form(lang, sender=sender, contact=contact, responsible=responsible,
                 person_id=person_id, row_id=row_id, seed=seed)
    # sent_at stays NULL, as on the other offline rows: nobody knows when the
    # file is sent. created_at is when it was issued.
    db.execute(
        """INSERT INTO person_questionnaires (
               id, person_id, token, questions, status, sent_at, expires_at, lang, sender
           ) VALUES (?, ?, ?, ?, 'sent', NULL, ?, ?, ?)""",
        (row_id, person_id, f"{TOKEN_PREFIX}{secrets.token_hex(16)}",
         json.dumps({"kind": "selfform", "version": FORM_VERSION, "seed": seed}),
         expires_at, lang, sender),
    )
    db.conn.commit()
    return {"row_id": row_id, "lang": lang, "expires_at": expires_at, "form": built}


def blank_form(lang: str | None, *, sender: str | None, contact: str | None = None,
               responsible: str | None = None,
               allow_unreviewed: bool = False) -> dict[str, Any]:
    """A blank form: guarded like any send, and NO row (contract r2 B1)."""
    lang = require_selfform_language(lang, allow_unreviewed=allow_unreviewed)
    return {"row_id": None, "lang": lang,
            "form": form(lang, sender=sender_for(sender), contact=contact,
                         responsible=responsible)}


def load_row(row_id: Any) -> dict[str, Any] | None:
    """One self-form row (server side; the token is dropped), or None."""
    from okuro.db import get_db

    row = get_db().fetchone(
        "SELECT * FROM person_questionnaires WHERE id = ? AND token LIKE ?",
        (str(row_id or ""), f"{TOKEN_PREFIX}%"))
    if not row:
        return None
    r = dict(row)
    r.pop("token", None)
    return r


__all__ = [
    "ACCESS_CONSENT_VERSION", "ACCESS_CONSENT_VERSIONS", "BadContact", "BadResponsible",
    "CONTACT_MAX",
    "CORE_ORDER", "CROSS_RULES", "CatalogueIncomplete", "EMAIL_RE", "EXPIRES_DAYS",
    "FORMAT_ANSWERS", "FORM_KIND", "LANGUAGE_CHOICES",
    "NoSender", "OPTIONAL_ORDER", "PAYLOAD_KIND", "PAYLOAD_VERSIONS", "PRACTICAL_ORDER",
    "PersonInactive", "RESPONSIBLE_MAX", "ROW_PREFIX", "SCALE", "SELFFORM_NOTICE_VERSION",
    "SELFFORM_NOTICE_VERSIONS", "SIDES", "SelfformRefused", "TOKEN_PREFIX",
    "access_consent_digest", "blank_form", "catalogue", "contact_for", "form", "issue_form",
    "languages",
    "load_row", "notice_digest", "practical_order", "require_active",
    "require_selfform_language", "responsible_for", "sender_for", "sides_for",
    "slider_order",
]
