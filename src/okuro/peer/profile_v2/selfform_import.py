# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: peer.profile_v2.selfform_import — import a returned self-form file:
#   dry-run (validate per key, identity, old → new diff, "kept, no effect
#   yet", low-information flag) and apply (stated values with writer
#   self:<row id>, the row's consent record, access-needs withdrawal).
# index: limits | refusals | payload_digest | import_selfform | _shape |
#   _identity | _validate | _diff | _apply | _withdraw
# AGENT_HEADER_END -->
"""Importing a self-form file (contract r2 §1 B1, M4–M7, M10, m3).

ONE GATE FOR BOTH STEPS. The dry-run and the apply run the same plan: the
apply is the dry-run plus the writes, so the owner approves exactly what is
written. Every refusal of the WHOLE file (shape, consent, unknown or closed
form, expiry, a reused response) is raised before the first write; a bad
KEY is refused alone and listed in ``refused``.

VALUES GO THROUGH THE STORE'S GATE. Each key is validated with
``store.encode_value`` and only accepted keys reach ``store.put_values``
(all-or-nothing, so the pre-filter is what lets the rest land), as source
``stated``, writer ``self:<row id>``. ``write_values`` is never called
directly: it does not validate.

IDENTITY. A per-person file names its row; the person comes from the row,
never from the file. A blank file creates a person, or matches one by email
— labelled ``email_unverified``, because the respondent typed it, and an
apply then needs ``confirm_email_match``. A blank file never writes or
withdraws access needs on an existing person.

WHAT THE ROW KEEPS (M5). The consent record, the response id, a digest of
the file, which keys were taken — never a value, and never the access needs
(health-adjacent; the store holds them under their own consent).
Withdrawal clears them on every lens and redacts their history rows.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from datetime import datetime, timezone
from typing import Any

from okuro.peer.profile_v2 import registry as R
from okuro.peer.profile_v2.selfform import (
    ACCESS_CONSENT_VERSIONS,
    CROSS_RULES,
    EMAIL_RE,
    PAYLOAD_KIND,
    PAYLOAD_VERSIONS,
    ROW_PREFIX,
    SELFFORM_NOTICE_VERSIONS,
    SIDES,
    TOKEN_PREFIX,
    SelfformRefused,
    load_row,
    practical_order,
    slider_order,
)

MAX_BYTES = 64 * 1024
# The deepest legitimate payload is 4 (file → practical → language → item);
# a parser fed 60 KB of "[" recurses until it crashes (review m9).
MAX_DEPTH = 8
RESPONSE_ID_RE = re.compile(r"^[0-9a-f]{32}$")   # 128 bits from the page
ROW_ID_RE = re.compile(rf"^{ROW_PREFIX}[0-9a-f]{{16}}$")
# Low information (contract r2 M3): most answers "either", or a fill faster
# than reading the questions allows.
LOW_INFO_EITHER = 10
LOW_INFO_SECONDS = 90
_REDACTED = json.dumps({"redacted": True})
_TOP_KEYS = frozenset({
    "kind", "version", "row_id", "response_id", "lang", "seed", "sides",
    "started_at", "finished_at", "subject", "consent", "access_consent",
    "access_withdraw", "sliders", "practical",
})
_ACCESS = "access_needs"

# Per-key refusals (review m8): ``{key, code, message}``. The message is a
# sentence for the owner; the store's raw validation text never reaches it.
REFUSAL_MESSAGES: dict[str, str] = {
    "unknown_key": "This question is not part of the self-form, so the answer was left out.",
    "invalid_value": "This answer is not one of the offered choices, so it was left out.",
    "not_asked": "The self-form does not ask which formats are the only ones allowed, so "
                 "this answer was left out.",
    "existing_person": "A blank form never changes the access needs of someone already in "
                       "your contacts. Send them a personal form instead.",
    "consent_missing": "Access needs are kept only with their own consent, and this file has "
                       "none, so they were left out.",
    "consent_mismatch": "The two consents for access needs disagree, so the access needs were "
                        "left out.",
    "cross_rule": "These formats contradict an access need, so the formats were left out and "
                  "the access need is kept.",
    "invalid_email": "The email address is not valid, so the person is imported without it.",
}
# Plain words for a broken cross-rule, by (need, rule, need stated in this file).
_RULE_WORDS: dict[tuple[str, str, bool], str] = {
    ("no_calls", "never", True): "no calls, yet calls are not ruled out",
    ("no_calls", "never", False): "no calls, yet calls are preferred",
    ("audio_version", "not_never", True): "an audio version, yet audio is ruled out",
    ("audio_version", "not_never", False): "an audio version, yet audio is ruled out",
}


def _refuse(refused: list[dict], key: str, code: str, message: str | None = None) -> None:
    refused.append({"key": key, "code": code, "message": message or REFUSAL_MESSAGES[code]})


class FormClosed(SelfformRefused):
    """Already imported (the row, or this response id) — never twice."""

    status_code = 409
    code = "closed"


class FormExpired(SelfformRefused):
    """The issued form expired or was revoked; the owner re-issues it."""

    status_code = 410
    code = "expired"


class WrongPerson(SelfformRefused):
    """The file belongs to another person than the one the import is for."""

    status_code = 409
    code = "wrong_person"


class ConfirmRequired(SelfformRefused):
    """An unverified email match is applied only on explicit confirmation."""

    status_code = 409
    code = "confirm_required"

    def __init__(self, person_id: str):
        super().__init__(f"The file's email matches {person_id}, but the respondent typed it "
                         "(unverified). Apply again with confirm_email_match to write to "
                         "that person.")
        self.detail.update(confirm="email_match", person_id=person_id)


class PayloadTooLarge(SelfformRefused):
    status_code = 413
    code = "too_large"


class IdentityTaken(SelfformRefused):
    """The new person's id was created since the plan; import again."""

    status_code = 409
    code = "identity_taken"


class PlanRequired(SelfformRefused):
    """An apply names the dry-run plan the owner reviewed (``plan``)."""

    code = "plan_required"


class PlanChanged(SelfformRefused):
    """The server-side plan is no longer the reviewed one: run the dry-run again."""

    status_code = 409
    code = "plan_changed"


class PayloadTooDeep(SelfformRefused):
    code = "too_deep"


class ConsentRefused(SelfformRefused):
    """No valid agreement to the self-form's notice (survey_intake.ConsentMissing)."""

    code = "consent"


class UnknownForm(LookupError):
    """No self-form row has this id (→ 404)."""


def json_depth(text: str) -> int:
    """The deepest bracket nesting in JSON ``text``, without parsing it.
    Brackets inside strings are text; escapes are honoured."""
    depth = deepest = 0
    in_string = escaped = False
    for ch in text:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch in "[{":
            depth += 1
            deepest = max(deepest, depth)
        elif ch in "]}":
            depth -= 1
    return deepest


def parse_file(raw: bytes) -> Any:
    """The body of an import request, parsed — or a coded refusal: too large
    (413), too deep (400 too_deep, checked before the parser can recurse),
    not JSON (400 refused)."""
    if len(raw) > MAX_BYTES:
        raise PayloadTooLarge(f"a self-form file is at most {MAX_BYTES} bytes")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise SelfformRefused("the body is not a JSON self-form file") from None
    if json_depth(text) > MAX_DEPTH:
        raise PayloadTooDeep(f"the file nests deeper than {MAX_DEPTH} levels; "
                             "it is not a self-form file")
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        raise SelfformRefused("the body is not a JSON self-form file") from None


def payload_digest(payload: Any) -> str:
    """sha256 of the file's canonical JSON — what the row keeps instead of it."""
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ── shape ────────────────────────────────────────────────────────────────


def _shape(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise SelfformRefused("a self-form file is a JSON object")
    size = len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    if size > MAX_BYTES:
        raise PayloadTooLarge(f"the file is {size} bytes; a self-form file is at most {MAX_BYTES}")
    unknown = sorted(set(payload) - _TOP_KEYS)
    if unknown:
        raise SelfformRefused(f"unknown field(s) in the file: {', '.join(unknown)}")
    if payload.get("kind") != PAYLOAD_KIND:
        raise SelfformRefused(f"not a self-form file (kind must be {PAYLOAD_KIND!r})")
    version = payload.get("version")
    if isinstance(version, bool) or version not in PAYLOAD_VERSIONS:
        raise SelfformRefused(f"unsupported file version {version!r}; supported: "
                              f"{', '.join(map(str, PAYLOAD_VERSIONS))}")
    if not RESPONSE_ID_RE.fullmatch(str(payload.get("response_id") or "")):
        raise SelfformRefused("response_id must be 32 lowercase hex characters")
    row_id = payload.get("row_id")
    if row_id is not None and not (isinstance(row_id, str) and ROW_ID_RE.fullmatch(row_id)):
        raise SelfformRefused(f"row_id {row_id!r} is not a self-form id")
    lang = payload.get("lang")
    if not isinstance(lang, str) or not R.LANGUAGE_PATTERN.fullmatch(lang):
        raise SelfformRefused("lang must be a language tag")
    seed = payload.get("seed")
    if seed is not None and (isinstance(seed, bool) or not isinstance(seed, int)):
        raise SelfformRefused("seed must be an integer")
    sides = payload.get("sides") or {}
    if not isinstance(sides, dict) or any(
            k not in R.SLIDER_BY_KEY or v not in SIDES for k, v in sides.items()):
        raise SelfformRefused(f"sides must map slider keys to one of {', '.join(SIDES)}")
    for key in ("sliders", "practical"):
        if not isinstance(payload.get(key) or {}, dict):
            raise SelfformRefused(f"{key} must be an object")
    subject = payload.get("subject")
    if subject is not None and (not isinstance(subject, dict)
                                or set(subject) - {"display_name", "email"}
                                or any(not isinstance(v, (str, type(None)))
                                       for v in subject.values())):
        raise SelfformRefused("subject is {display_name, email} (strings) or null")
    if payload.get("access_consent") is not None and not isinstance(payload["access_consent"], dict):
        raise SelfformRefused("access_consent must be an object or null")
    if not isinstance(payload.get("access_withdraw", False), bool):
        raise SelfformRefused("access_withdraw must be true or false")
    for key in ("started_at", "finished_at"):
        if payload.get(key) is not None and not isinstance(payload[key], str):
            raise SelfformRefused(f"{key} must be an ISO 8601 string")
    return payload


# ── identity ─────────────────────────────────────────────────────────────


def _contact_email(db, person_id: str | None) -> str | None:
    row = db.fetchone("SELECT contact FROM persons WHERE id = ?", (person_id,)) if person_id else None
    try:
        contact = json.loads((row or {}).get("contact") or "{}")
    except (TypeError, ValueError):
        return None
    email = contact.get("email") if isinstance(contact, dict) else None
    return str(email).strip() or None if email else None


def _response_used(db, response_id: str) -> str | None:
    """The id of a self-form row that already holds this response, or None."""
    for r in db.fetchall(
            "SELECT id, responses FROM person_questionnaires "
            "WHERE token LIKE ? AND responses IS NOT NULL", (f"{TOKEN_PREFIX}%",)):
        try:
            if (json.loads(r["responses"]) or {}).get("response_id") == response_id:
                return r["id"]
        except (TypeError, ValueError, AttributeError):
            continue
    return None


def _expired(expires_at: Any) -> bool:
    if not expires_at:
        return False
    try:
        exp = datetime.strptime(str(expires_at)[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return False
    return exp.replace(tzinfo=timezone.utc) < datetime.now(timezone.utc)


def _identity(db, payload: dict, refused: list[dict]) -> dict[str, Any]:
    """``{mode, row, match, person_id, existing, display_name, email,
    possible_duplicate_of}`` — reads only."""
    from okuro.peer.profile_v2.selfform import require_active
    from okuro.peer.survey_intake import resolve_blank_identity

    row_id = payload.get("row_id")
    if row_id:
        row = load_row(row_id)
        if not row:
            raise UnknownForm(f"no self-form {row_id!r}")
        if payload.get("subject") is not None:
            raise SelfformRefused("a per-person file carries no identity (subject must be null)")
        status = row.get("status")
        if status in ("expired", "revoked") or (status == "sent" and _expired(row.get("expires_at"))):
            raise FormExpired(f"self-form {row_id} is {status if status != 'sent' else 'expired'} "
                              f"(expires_at {row.get('expires_at')}); issue a new one")
        if status != "sent":
            raise FormClosed(f"self-form {row_id} was already imported"
                             + (f" on {row['applied_at']}" if row.get("applied_at") else ""))
        pid = row["person_id"]
        require_active(db, pid)
        ident = {"mode": "per_person", "row": row, "match": "form", "person_id": pid,
                 "existing": True, "possible_duplicate_of": None, "email": None}
    else:
        subject = payload.get("subject") or {}
        name = str(subject.get("display_name") or "").strip()[:120]
        if not name:
            raise SelfformRefused("a blank self-form needs subject.display_name")
        email = str(subject.get("email") or "").strip()[:200] or None
        if email and not EMAIL_RE.fullmatch(email):
            _refuse(refused, "subject.email", "invalid_email")
            email = None
        # The one blank-identity rule (v1's blank import uses it too); an email
        # match is labelled unverified here, because the respondent typed it.
        who = resolve_blank_identity(db, name, email)
        pid, duplicate_of = who["person_id"], who["duplicate_of"]
        existing = who["match"] == "email"
        match = "email_unverified" if existing else who["match"]
        stored = _contact_email(db, pid if existing else duplicate_of)
        ident = {"mode": "blank", "row": None, "match": match, "person_id": pid,
                 "existing": existing, "possible_duplicate_of": duplicate_of, "name": name,
                 "identity": who,
                 "email": {"payload": email, "stored": stored, "verified": False,
                           "mismatch": bool(email and stored and email.lower() != stored.lower())}}
    used = _response_used(db, payload["response_id"])
    if used:
        raise FormClosed(f"this response was already imported (self-form row {used})")
    if ident["existing"]:
        stored_name = db.fetchone("SELECT display_name FROM persons WHERE id = ?",
                                  (ident["person_id"],))
        ident["display_name"] = (stored_name or {}).get("display_name") or ident["person_id"]
    else:
        ident["display_name"] = ident["name"]
    return ident


# ── values ───────────────────────────────────────────────────────────────


def _access_consent_ok(raw: Any) -> bool:
    from okuro.peer.survey_intake import to_db_timestamp

    return (isinstance(raw, dict) and raw.get("agreed") is True
            and raw.get("version") in ACCESS_CONSENT_VERSIONS
            and bool(to_db_timestamp(raw.get("given_at"))))


def _stored_needs(current: dict) -> set[str]:
    value = (current.get(_ACCESS) or {}).get("value")
    return set(value.get("needs") or []) if isinstance(value, dict) \
        and value.get("consent") is True else set()


def _broken_rules(needs: set[str], formats: dict, *, in_file: bool) -> list[dict]:
    """The CROSS_RULES ``formats`` breaks for ``needs``.

    A need stated in the SAME file is held to the rule as the page applies
    it (no_calls puts call in never). A need already STORED is held only
    against an outright contradiction (call preferred, audio never): the
    page did not know it, and "Fine" for a container contradicts nothing.
    """
    out = []
    for r in CROSS_RULES:
        if r["need"] not in needs:
            continue
        if r["rule"] == "not_never":
            bad = r["container"] in formats.get("never", [])
        elif in_file:
            bad = r["container"] not in formats.get("never", [])
        else:
            bad = r["container"] in formats.get("preferred", [])
        if bad:
            out.append(r)
    return out


def _validate(payload: dict, ident: dict, refused: list[dict], current: dict,
              warnings: list[dict]) -> dict[str, Any]:
    """``{sliders, practical, withdraw}`` of accepted values; refusals and
    warnings appended. ``current`` = the stored 'all' rows (cross-rules are
    checked against the MERGED state: stored values + this file)."""
    from okuro.peer.profile_v2.store import ALL_LENS, encode_value

    def take(key: str, value: Any) -> Any:
        try:
            return encode_value(key, value, "stated", ALL_LENS)
        except ValueError:
            _refuse(refused, key, "invalid_value")
            return None

    sliders: dict[str, int] = {}
    for key, value in (payload.get("sliders") or {}).items():
        if key not in R.SLIDER_BY_KEY:
            _refuse(refused, key, "unknown_key")
        elif (v := take(key, value)) is not None:
            sliders[key] = v

    blank_existing = ident["mode"] == "blank" and ident["existing"]
    practical: dict[str, Any] = {}
    for key, value in (payload.get("practical") or {}).items():
        if key not in R.SELFFORM_PRACTICAL_KEYS:
            _refuse(refused, key, "unknown_key")    # incl. a key the form does not ask
        elif key == "formats" and isinstance(value, dict) and "required" in value:
            _refuse(refused, key, "not_asked")
        elif key == _ACCESS:
            if blank_existing:
                _refuse(refused, key, "existing_person")
            elif not _access_consent_ok(payload.get("access_consent")):
                _refuse(refused, key, "consent_missing")
            elif not (isinstance(value, dict) and value.get("consent") is True):
                _refuse(refused, key, "consent_mismatch")
            elif (v := take(key, value)) is not None:
                practical[key] = v
        elif (v := take(key, value)) is not None:
            practical[key] = v

    withdraw = bool(payload.get("access_withdraw"))
    if withdraw and blank_existing:
        _refuse(refused, "access_withdraw", "existing_person",
                "A blank form never withdraws the access needs of someone already in your "
                "contacts. Send them a personal form instead.")
        withdraw = False
    elif withdraw and not ident["existing"]:
        withdraw = False   # a new person has nothing to withdraw

    # Cross-rules on the MERGED state (review m2): this file's needs, else the
    # stored ones (none once withdrawn); this file's formats, else the stored.
    in_file = _ACCESS in practical
    needs = (set(practical[_ACCESS]["needs"]) if in_file
             else set() if withdraw else _stored_needs(current))
    formats = practical.get("formats")
    if formats and needs:
        broken = _broken_rules(needs, formats, in_file=in_file)
        if broken:
            del practical["formats"]
            _refuse(refused, "formats", "cross_rule",
                    "These formats contradict an access need ("
                    + "; ".join(_RULE_WORDS[(r["need"], r["rule"], in_file)] for r in broken)
                    + "), so the formats were left out and the access need is kept.")
    elif in_file and needs:
        stored_formats = (current.get("formats") or {}).get("value")
        if isinstance(stored_formats, dict):
            broken = _broken_rules(needs, stored_formats, in_file=False)
            if broken:
                # The consented need is the stronger statement and is kept; the
                # stored formats are not this file's to change.
                warnings.append({"code": "stored_formats_conflict", "message": (
                    "The new access needs contradict formats stored earlier ("
                    + "; ".join(_RULE_WORDS[(r["need"], r["rule"], False)] for r in broken)
                    + "). The access needs are kept; check the formats in the profile.")})
    return {"sliders": sliders, "practical": practical, "withdraw": withdraw}


def _effect(key: str, value: Any, poles: dict) -> str:
    if key in R.SLIDER_BY_KEY:
        if value == 3:
            return "no_instruction"
        pole = "low" if value < 3 else "high"
        return "active" if (poles.get(key) or {}).get(pole, {}).get("active") else "kept_no_effect_yet"
    return "routing" if key == "formats" else "fixed_line"


def _withdraw_lenses(db, person_id: str) -> list[str]:
    from okuro.peer.profile_v2.store import NONE

    out = []
    for r in db.fetchall("SELECT lens, value FROM person_profile_values "
                         "WHERE person_id = ? AND key = ?", (person_id, _ACCESS)):
        try:
            if json.loads(r["value"]) != NONE:
                out.append(r["lens"])
        except (TypeError, ValueError):
            out.append(r["lens"])
    return sorted(out)


def _history_rows(db, person_id: str) -> int:
    row = db.fetchone("SELECT COUNT(*) AS n FROM person_profile_history WHERE person_id = ? "
                      "AND axis = ? AND field_path LIKE 'profile_v2.%'", (person_id, _ACCESS))
    return int((row or {}).get("n") or 0)


def _plan_digest(ident: dict, accepted: dict, changes: list[dict],
                 withdraw_lenses: list[str], response_id: str) -> str:
    """What the owner reviewed, as one fingerprint: who (mode, row, match,
    person, duplicate), what (every accepted value, the withdrawal) and what
    it replaces (each change's old value and source). The allowlist standing
    is left out: a re-measured pole is no reason to re-review."""
    body = {
        "mode": ident["mode"], "row_id": ident["row"]["id"] if ident["row"] else None,
        "response_id": response_id, "match": ident["match"], "person_id": ident["person_id"],
        "possible_duplicate_of": ident["possible_duplicate_of"],
        "sliders": accepted["sliders"], "practical": accepted["practical"],
        "withdraw": accepted["withdraw"], "withdraw_lenses": withdraw_lenses,
        "old": {c["key"]: c["old"] and [c["old"]["value"], c["old"]["source"]] for c in changes},
    }
    raw = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _plan(payload: dict) -> dict[str, Any]:
    from okuro.db import get_db
    from okuro.peer.profile_v2.select import allowlist_view
    from okuro.peer.profile_v2.store import ALL_LENS, lens_rows
    from okuro.peer.survey_intake import ConsentMissing, fill_times, require_consent

    db = get_db()
    try:
        consent = require_consent(payload.get("consent"), known=SELFFORM_NOTICE_VERSIONS)
    except ConsentMissing as exc:
        raise ConsentRefused(str(exc)) from None
    refused: list[dict] = []
    warnings: list[dict] = []
    ident = _identity(db, payload, refused)
    current = lens_rows(ident["person_id"], ALL_LENS, db=db) if ident["existing"] else {}
    accepted = _validate(payload, ident, refused, current, warnings)

    poles = allowlist_view(db)["sliders"]
    changes = []
    order = slider_order()
    keyed = ([(k, accepted["sliders"]) for k in order["core"] + order["optional"]]
             + [(k, accepted["practical"]) for k in practical_order()])
    for key, bucket in keyed:
        if key not in bucket:
            continue
        old = current.get(key)
        new = bucket[key]
        changes.append({
            "key": key, "kind": "slider" if key in R.SLIDER_BY_KEY else "practical",
            "old": {k: old[k] for k in ("value", "source", "writer")} if old else None,
            "new": new,
            "change": "unchanged" if old and old["value"] == new and old["source"] == "stated"
                      else "set",
            "effect": _effect(key, new, poles),
            "replaces": old["source"] if old and old["source"] != "stated" else None,
        })
    withdraw_lenses = _withdraw_lenses(db, ident["person_id"]) if accepted["withdraw"] else []
    if accepted["withdraw"] and _ACCESS not in accepted["practical"] and current.get(_ACCESS):
        old = current[_ACCESS]
        changes.append({"key": _ACCESS, "kind": "practical",
                        "old": {k: old[k] for k in ("value", "source", "writer")},
                        "new": None, "change": "clear", "effect": "cleared", "replaces": None})

    digest = _plan_digest(ident, accepted, changes, withdraw_lenses, payload["response_id"])
    started, finished = fill_times(payload.get("started_at"), payload.get("finished_at"))
    seconds = None
    if started and finished:
        fmt = "%Y-%m-%d %H:%M:%S"
        seconds = int((datetime.strptime(finished, fmt) - datetime.strptime(started, fmt))
                      .total_seconds())
    either = sum(1 for v in accepted["sliders"].values() if v == 3)
    reasons = (["either"] if either >= LOW_INFO_EITHER else []) + (
        ["fast"] if seconds is not None and seconds < LOW_INFO_SECONDS else [])
    return {
        "payload": payload, "consent": consent, "ident": ident, "accepted": accepted,
        "started_at": started, "answered_at": finished,
        "view": {
            "mode": ident["mode"],
            "plan": digest,
            "row_id": ident["row"]["id"] if ident["row"] else None,
            "response_id": payload["response_id"],
            "lang": payload["lang"],
            "match": ident["match"],
            "person_id": ident["person_id"],
            "display_name": ident["display_name"],
            "created": False,
            "possible_duplicate_of": ident["possible_duplicate_of"],
            "email": ident["email"],
            "needs_confirm": ident["match"] == "email_unverified",
            "changes": changes,
            "refused": refused,
            "warnings": warnings,
            "kept_no_effect_yet": [c["key"] for c in changes if c["effect"] == "kept_no_effect_yet"],
            "low_information": {"flag": bool(reasons), "reasons": reasons, "either": either,
                                "answered": len(accepted["sliders"]), "of": len(R.slider_keys()),
                                "seconds": seconds},
            "access": {"given": _ACCESS in (payload.get("practical") or {}),
                       "accepted": _ACCESS in accepted["practical"],
                       "withdraw": accepted["withdraw"], "withdraw_lenses": withdraw_lenses,
                       "history_rows": _history_rows(db, ident["person_id"])
                       if accepted["withdraw"] else 0},
        },
    }


# ── apply ────────────────────────────────────────────────────────────────


def _row_record(plan: dict) -> str:
    """What the row keeps: consent, ids, digest, which keys — no value, and
    no access-needs field at all (M5)."""
    payload, view, accepted = plan["payload"], plan["view"], plan["accepted"]
    access_consent = payload.get("access_consent") if view["access"]["accepted"] else None
    return json.dumps({
        "kind": "selfform", "version": payload["version"],
        "response_id": payload["response_id"], "digest": payload_digest(payload),
        "match": view["match"], "lang": payload["lang"], "seed": payload.get("seed"),
        "sides": payload.get("sides") or {},
        "keys": sorted(k for k in [*accepted["sliders"], *accepted["practical"]] if k != _ACCESS),
        "refused": sorted({r["key"] for r in view["refused"]
                           if r["key"] not in (_ACCESS, "access_withdraw")}),
        "access": {"consent_version": (access_consent or {}).get("version"),
                   "consent_given_at": (access_consent or {}).get("given_at"),
                   "written": view["access"]["accepted"],
                   "refused": view["access"]["given"] and not view["access"]["accepted"],
                   "withdraw": view["access"]["withdraw"]},
        "low_information": view["low_information"],
    }, sort_keys=True)


def _claim_row(db, plan: dict, record: str) -> None:
    """Per-person: ``sent → answered``, atomically, with the response re-checked."""
    row_id, consent = plan["view"]["row_id"], plan["consent"]
    with db.write():
        c = db.conn
        if _response_used(db, plan["payload"]["response_id"]):
            raise FormClosed("this response was imported concurrently — not twice")
        cur = c.execute(
            """UPDATE person_questionnaires
                  SET status = 'answered', responses = ?, started_at = ?, answered_at = ?,
                      consent_at = ?, notice_version = ?
                WHERE id = ? AND status = 'sent'""",
            (record, plan["started_at"], plan["answered_at"], consent["given_at"],
             consent["notice_version"], row_id))
        if cur.rowcount != 1:
            raise FormClosed(f"self-form {row_id} was imported concurrently — not twice")


def _insert_row(db, plan: dict, record: str) -> str:
    """Blank: the row is created at import (B1), the response re-checked."""
    consent = plan["consent"]
    row_id = f"{ROW_PREFIX}{secrets.token_hex(8)}"
    with db.write():
        if _response_used(db, plan["payload"]["response_id"]):
            raise FormClosed("this response was imported concurrently — not twice")
        db.conn.execute(
            """INSERT INTO person_questionnaires (
                   id, person_id, token, questions, responses, status, sent_at, started_at,
                   answered_at, lang, sender, consent_at, notice_version
               ) VALUES (?, ?, ?, ?, ?, 'answered', NULL, ?, ?, ?, ?, ?, ?)""",
            (row_id, plan["view"]["person_id"], f"{TOKEN_PREFIX}{secrets.token_hex(16)}",
             json.dumps({"kind": "selfform", "version": plan["payload"]["version"],
                         "seed": plan["payload"].get("seed")}),
             record, plan["started_at"], plan["answered_at"], plan["payload"]["lang"],
             consent.get("sender"), consent["given_at"], consent["notice_version"]))
    return row_id


def _create_person(plan: dict) -> None:
    from okuro.peer.survey_intake import BlankIdentityTaken, create_blank_person

    ident = plan["ident"]
    email = ident["email"]["payload"]
    try:
        create_blank_person(ident["identity"], ident["name"], source="a blank self-form",
                            contact={"email": email} if email else None)
    except BlankIdentityTaken as exc:
        raise IdentityTaken(str(exc)) from None


def _withdraw(db, person_id: str, lenses: list[str], writer: str, *,
              keep_all_lens: bool) -> int:
    """Clear access needs on every lens, then redact their history (M5).

    ``keep_all_lens``: the file states new needs for 'all', so that lens is
    written, not cleared. Returns the number of history rows redacted.
    """
    from okuro.peer.profile_v2.store import ALL_LENS, _person_hats, put_values

    hats = _person_hats(db, person_id)
    orphans = []
    for lens in lenses:
        if lens == ALL_LENS and keep_all_lens:
            continue
        if lens != ALL_LENS and lens not in hats:
            orphans.append(lens)    # its hat is gone: unread, and unwritable via the store
            continue
        put_values(person_id, lens=lens, source="stated", practical={_ACCESS: None},
                   writer=writer)
    with db.write():
        for lens in orphans:
            db.conn.execute("DELETE FROM person_profile_values "
                            "WHERE person_id = ? AND lens = ? AND key = ?",
                            (person_id, lens, _ACCESS))
        # Everything given BEFORE this import goes: every old value, and every
        # new value written by anyone else. This import's own new statement
        # (source "stated@<writer>…") stays readable (review m3).
        cur = db.conn.execute(
            """UPDATE person_profile_history
                  SET old_value = CASE WHEN old_value IS NULL THEN NULL ELSE ? END,
                      new_value = CASE WHEN new_value IS NULL OR source LIKE ? THEN new_value
                                       ELSE ? END
                WHERE person_id = ? AND axis = ? AND field_path LIKE 'profile_v2.%'""",
            (_REDACTED, f"stated@{writer}%", _REDACTED, person_id, _ACCESS))
    return cur.rowcount


def _undo(db, ident: dict, row_id: str | None, created: bool) -> None:
    """Take back whatever a failed apply wrote, so nothing of the file stays
    half-imported and a retry plans exactly as before (review M1).

    The steps are separate transactions (person_add and put_values commit on
    their own), so this compensates: a claimed per-person row goes back to
    ``sent``; a blank row is deleted; a person THIS apply created is erased
    when nothing else names it yet. Never raises over the original failure.
    """
    import logging

    from okuro.peer.persons import person_erase

    pid = ident["person_id"]
    try:
        if row_id and ident["mode"] == "per_person":
            db.execute("UPDATE person_questionnaires SET status = 'sent', responses = NULL, "
                       "started_at = NULL, answered_at = NULL, consent_at = NULL, "
                       "notice_version = NULL WHERE id = ? AND status = 'answered'", (row_id,))
        elif row_id:
            db.execute("DELETE FROM person_questionnaires WHERE id = ?", (row_id,))
        db.conn.commit()
        if created and not any(db.fetchone(f"SELECT 1 FROM {t} WHERE person_id = ?", (pid,))
                               for t in ("person_questionnaires", "person_profile_values")):
            person_erase(pid)
    except Exception:  # noqa: BLE001 — the original failure is what the caller must see
        logging.getLogger(__name__).exception("self-form: undo of a failed apply for %s", pid)


def _apply(plan: dict, *, confirm_email_match: bool) -> dict[str, Any]:
    from okuro.db import get_db
    from okuro.peer.profile_v2.store import ALL_LENS, put_values

    db = get_db()
    view, accepted, ident = plan["view"], plan["accepted"], plan["ident"]
    if view["needs_confirm"] and not confirm_email_match:
        raise ConfirmRequired(view["person_id"])
    record = _row_record(plan)
    created = False
    row_id: str | None = None
    try:
        if ident["mode"] == "per_person":
            _claim_row(db, plan, record)
            row_id = view["row_id"]
        else:
            if not ident["existing"]:
                _create_person(plan)
                created = True
            row_id = _insert_row(db, plan, record)
        writer = f"self:{row_id}"
        outcomes = put_values(view["person_id"], lens=ALL_LENS, source="stated",
                              sliders=accepted["sliders"], practical=accepted["practical"],
                              writer=writer)
        redacted = 0
        if accepted["withdraw"]:
            redacted = _withdraw(db, view["person_id"], view["access"]["withdraw_lenses"], writer,
                                 keep_all_lens=_ACCESS in accepted["practical"])
            if _ACCESS not in accepted["practical"] and ALL_LENS in view["access"]["withdraw_lenses"]:
                outcomes[_ACCESS] = "cleared"
    except Exception:
        _undo(db, ident, row_id, created)
        raise
    db.execute("UPDATE person_questionnaires SET status = 'applied', applied_at = datetime('now') "
               "WHERE id = ?", (row_id,))
    db.conn.commit()
    return {**view, "dry_run": False, "row_id": row_id, "created": created,
            "outcomes": outcomes, "redacted_history": redacted}


def import_selfform(
    payload: Any,
    *,
    dry_run: bool = True,
    confirm_email_match: bool = False,
    person_id: str | None = None,
    plan: str | None = None,
) -> dict[str, Any]:
    """Dry-run (default) or apply a returned self-form file.

    The dry-run returns ``plan``, a digest of exactly what it would do. An
    apply must pass it back: the server plans again and refuses with
    ``plan_changed`` (409) when the result is no longer the reviewed one —
    a name taken, an email now matching, a stored value moved — so the
    owner never approves one write and gets another (review M2).

    ``person_id``: the person the owner is importing for (the Profile tab),
    or the dry-run's own ``person_id`` on apply; a file for anyone else is
    refused. Raises SelfformRefused and its subclasses — each with
    ``detail = {message, code}`` and its own status — and UnknownForm (404).
    """
    planned = _plan(_shape(payload))
    view = planned["view"]
    if not dry_run:
        if not plan:
            raise PlanRequired("an apply needs the plan of the dry-run the owner reviewed")
        if plan != view["plan"]:
            raise PlanChanged("this file would now be imported differently from the check you "
                              "reviewed; run the check again")
    if person_id and person_id != view["person_id"]:
        raise WrongPerson(f"this file is for {view['person_id']}, not {person_id}")
    if dry_run:
        return {**view, "dry_run": True}
    return _apply(planned, confirm_email_match=confirm_email_match)


__all__ = [
    "ConfirmRequired", "ConsentRefused", "FormClosed", "FormExpired", "IdentityTaken",
    "LOW_INFO_EITHER", "LOW_INFO_SECONDS", "MAX_BYTES", "MAX_DEPTH", "PayloadTooDeep",
    "PayloadTooLarge", "PlanChanged", "json_depth", "parse_file",
    "PlanRequired", "REFUSAL_MESSAGES", "UnknownForm", "WrongPerson", "import_selfform",
    "payload_digest",
]
