# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: peer.profile_v2.store — person_profile_values: validated get/put per
#   (person, lens), source + confidence defaults, writer attribution, the
#   read-time role suggestion, the knowledge view, and the API Profile shape.
# index: constants | origin_of | person_authored | SOURCE_CLASS | origin_of_source_row |
#   accepted_fact | validate_slider | validate_practical | validate_presentation | hat_lens |
#   encode_value | lens_rows | Write | ProvenanceConflict | write_values |
#   put_values | suggestions | knowledge_view | profile_view
# AGENT_HEADER_END -->
"""Profile v2 storage (build contract §2, §4.2–4.3).

ABSENCE IS NOT NEUTRALITY. Unset is a missing row, never a stored 3. A role
default is a SUGGESTION computed at read from ROLE_DEFAULT_SLIDERS through the
registry's v1 origins — never written — so an assumption can never be read
back as an answer (the v1 defect: 8 of 17 persons carried a role prior that
rendered like a measurement).

LENS. ``'all'`` or an affiliations.id of THIS person. The column has no FK
(migration 232 says why): a lens whose hat row no longer exists is ignored on
every read here, and a write to it is refused.

WRITER. Every row names who wrote it: ``web:people-ng`` for the HTTP route,
``<provider>:<session>`` (persons.agent_writer) for an agent, the original
writer for a migrated value. An unattributed write to a real person is
refused — the PA3.3 rule persons.refuse_unattributed_write applies.

PROVENANCE (review M9). ``SOURCE_RANK``: a lower-rank set or clear over a
higher-rank value is refused (``ProvenanceConflict``, HTTP 409) unless the
caller passes override. Every change appends person_profile_history
(field_path ``profile_v2.<lens>``, axis = key, old → new {value, source},
source ``<source>@<writer>``). One transaction per request.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Literal, Mapping

from okuro.peer.profile_v2 import registry as R

ALL_LENS = "all"
SOURCES: tuple[str, ...] = ("stated", "your_view", "observed", "v1_survey", "v1_manual")
# What a PUT may claim. v1_* rows are written only by migrate_v1.
WRITE_SOURCES: tuple[str, ...] = ("stated", "your_view", "observed")
# Contract §2 X2a row: stated 0.9 · observed 0.7 · your_view 0.6 · v1_manual 0.6.
# v1_survey has no default: it carries its own ledger row's confidence.
DEFAULT_CONFIDENCE: dict[str, float] = {
    "stated": 0.9, "observed": 0.7, "your_view": 0.6, "v1_manual": 0.6,
}
WEB_WRITER = "web:people-ng"
# Provenance rank (lead ruling M9): a lower-rank write never silently replaces
# a higher-rank value — it needs override (the UI asks "Replace what they told
# you?"). What the person said outranks what the owner saw, which outranks the
# owner's view.
SOURCE_RANK: dict[str, int] = {
    "stated": 3, "v1_survey": 3, "observed": 2, "your_view": 1, "v1_manual": 1,
}
# A practical key on a HAT lens may say "nothing for this hat" (review m12):
# it overrides the 'all' value for that hat. merged_rows drops it, so every
# consumer sees the key as unset there.
NONE = "none"

# ORIGIN — who authored a row, from its source and writer. The ONE definition:
# the render hold-out (peer.scope), the self guard and the owner's badges all
# read it, never `stated` alone (THEY SAID = the person wrote it).
Origin = Literal["self", "about", "import", "owner", "agent", "migrated", "unknown"]
ORIGINS: tuple[str, ...] = ("self", "about", "import", "owner", "agent", "migrated", "unknown")
SELF_WRITER_PREFIX = "self:"          # a self-form import, writer self:<row id>
ABOUT_WRITER_PREFIX = "about:"        # the survey about a person, writer about:<session id>
IMPORT_WRITER_PREFIX = "import:"      # an accepted file/notes import trait, writer import:<import id>
# The only shapes okuro mints under those prefixes (review 887ded27 M-2): a
# self-form row id (selfform.ROW_PREFIX + 16 hex, selfform_import.ROW_ID_RE)
# or a blank import; a survey session id (survey_about.ROW_PREFIX + 16 hex);
# an import id (person_imports.ID_PREFIX + 12 hex). Anything else under the
# prefix is a writer nobody minted: unknown.
SELF_WRITER_RE = re.compile(r"self:(?:sf-[0-9a-f]{16}|blank-import)")
ABOUT_WRITER_RE = re.compile(r"about:ab-[0-9a-f]{16}")
IMPORT_WRITER_RE = re.compile(r"import:imp_[0-9a-f]{12}")
OWNER_WRITER = "web:people-ng@owner"  # a write under an owner session (B1)
AGENT_WRITER = "agent"                # an agent tool's writer when its session is unknown

# CAPTURE TOOLS (owner decision ed15516e, class scope): the survey about a
# person and the file/notes import. Neither may silently replace a value the
# owner set — origin owner, self or migrated (OWNER_HELD_ORIGINS; self keeps its
# own G2 code, person_authored). write_values refuses with 409
# owner_value_exists; only an explicit replace overrides. An identical value
# changes nothing, so the owner's origin stays. The survey answer asks the same
# over an accepted import's trait (decision 92eeb79f; capture_refusal).
CAPTURE_ORIGINS: frozenset[str] = frozenset({"about", "import"})
OWNER_HELD_ORIGINS: frozenset[str] = frozenset({"owner", "self", "migrated"})
# A capture tool's same value is "unchanged" over these at any rank (same_value_kept).
_SAME_VALUE_KEPT_ORIGINS: frozenset[str] = OWNER_HELD_ORIGINS | {"import"}


def origin_of(source: str | None, writer: str | None) -> str:
    """``self`` · ``about`` · ``import`` · ``owner`` · ``agent`` · ``migrated``
    · ``unknown``.

    self: a minted self-form writer (``SELF_WRITER_RE``) OR source
    ``v1_survey`` (the person's own v1 answers, writer ``survey:<id>``).
    about: a minted survey-about writer (``ABOUT_WRITER_RE``). import: an
    accepted file/notes import trait (``IMPORT_WRITER_RE``, owner decision
    ed15516e: its own origin, so peer.scope can treat it apart from
    ``about``). owner: an
    owner-session write. migrated: the owner's v1 manual value. agent:
    ``<provider>:<session>`` for a provider okuro knows
    (work_identity.known_agent_provider), or the bare ``agent`` label an
    agent tool writes when its session is unknown. Anything else — a writer
    nobody can name, a self:/about: writer in a shape okuro never mints,
    ``web:people-ng`` without an owner session — is ``unknown``, and every
    policy that lists unknown holds it out (fail closed).
    """
    writer = writer or ""
    if SELF_WRITER_RE.fullmatch(writer) or source == "v1_survey":
        return "self"
    if ABOUT_WRITER_RE.fullmatch(writer):
        return "about"
    if IMPORT_WRITER_RE.fullmatch(writer):
        return "import"
    if writer == OWNER_WRITER:
        return "owner"
    if source == "v1_manual":
        return "migrated"
    if writer == AGENT_WRITER:
        return "agent"
    from okuro.sense.work_identity import known_agent_provider

    provider, sep, session = writer.partition(":")
    if sep and session and known_agent_provider(provider):
        return "agent"
    return "unknown"


def person_authored(source: str | None, writer: str | None) -> bool:
    """True for a value the person wrote themselves (origin ``self``)."""
    return origin_of(source, writer) == "self"


# LEGACY LEDGER ROWS (D-B1-1). Before the writer-bug fix the HTTP routes
# stored a caller CHANNEL as the writer — "web" (persons, crm), the relation
# route's "web:people-ng", the slider route's "web:people-page" — behind the
# owner gate, so a person_sources row with one of these writers is the
# owner's. Mapped here, read ONLY by origin_of_source_row. It is no write
# credential (review m-4): owner_side never consults it, because after the
# fix no route passes these labels and honouring one made the bare string an
# owner credential for any Python caller.
CHANNEL_WRITERS: Mapping[str, str] = MappingProxyType({
    "web": OWNER_WRITER, "web:people-ng": OWNER_WRITER, "web:people-page": OWNER_WRITER,
})
OWNER_SIDE: frozenset[str] = frozenset({"owner", "self", "about"})


def owner_side(writer: str | None) -> bool:
    """THE WRITE SIDE (B1, frozen v1 §1 D-B1-4): may this writer write
    owner-level columns? True for the owner session's writer
    (require_owner(request).writer), the person themself, or the survey about
    them — read off origin_of, no second classifier. A bare channel label is
    not the owner (review m-4)."""
    return origin_of(None, (writer or "").strip()) in OWNER_SIDE


# A person_sources row's ledger class by source_type — the ONE map (frozen
# shapes §5.3 facts, B1's Proposal.current; lead ruling): self · owner ·
# public · guess. An agent's claim (manual, inferred) and a role preset are
# a GUESS until the owner accepts one; a type not listed is a guess too.
SOURCE_CLASS: Mapping[str, str] = {
    "questionnaire": "self", "negotiated": "self",
    "owner": "owner", "eml": "owner", "notes": "owner", "pdf": "owner",
    "web": "public", "url": "public",
    "manual": "guess", "inferred": "guess", "preset": "guess",
}
_SELF_SOURCE_TYPES = frozenset(t for t, c in SOURCE_CLASS.items() if c == "self")
# Who stands behind a row whose writer names nobody: the owner dropped the
# file or applied the preset; web/url/manual/inferred are written by agents
# only (sources.AGENT_SOURCE_TYPES, proposals the owner accepts).
_OWNER_SOURCE_TYPES = frozenset({"owner", "eml", "notes", "pdf", "preset"})
_AGENT_SOURCE_TYPES = frozenset({"web", "url", "manual", "inferred"})


# "You accepted" (lead ruling): an applied fact the owner took from someone
# else — an agent's claim, or a writer nobody can name. The owner's own
# statements and the person's are not "accepted". ONE rule: Owner360 facts
# and Proposal.current both read it.
ACCEPTED_ORIGINS: frozenset[str] = frozenset({"agent", "unknown"})


def origin_of_stored_label(writer: str | None) -> str:
    """The Origin of a writer label STORED on a ledger or history row — the
    one label mapping for rows written before the owner-session writer
    existed: a legacy caller channel ("web", "web:people-ng",
    "web:people-page") was the owner's page (lead ruling D-B1-1), every other
    label reads as :func:`origin_of` reads it. A live write never passes
    through here (owner_side: a bare channel is no owner credential, m-4).
    """
    w = (writer or "").strip()
    return origin_of(None, CHANNEL_WRITERS.get(w, w)) if w else "unknown"


def accepted_fact(origin: str | None) -> bool:
    """True for an applied ledger row of an origin the owner ACCEPTED."""
    return origin in ACCEPTED_ORIGINS


def source_class_of(source_type: str | None) -> str:
    """The ledger class of a person_sources ``source_type``."""
    return SOURCE_CLASS.get(source_type or "", "guess")


def origin_of_source_row(source_type: str | None, writer: str | None) -> str:
    """The Origin of a person_sources row — the ONE mapping for facts and
    proposals.

    The person's own answers (questionnaire, negotiated) are ``self``. Else a
    writer okuro can name decides, exactly as :func:`origin_of` names it
    (self: · about: · the owner session · a known agent · the bare agent
    label — the PA3.3 ref-backfilled writers included), a legacy caller
    channel read through CHANNEL_WRITERS. A writer that names
    nobody leaves it to the source type: owner for the owner's own tier and
    the files and presets the owner applied, agent for the agent-only
    proposal types; anything else is ``unknown`` (fail closed).
    """
    if source_type in _SELF_SOURCE_TYPES:
        return "self"
    named = origin_of_stored_label(writer)
    if named != "unknown":
        return named
    if source_type in _OWNER_SOURCE_TYPES:
        return "owner"
    if source_type in _AGENT_SOURCE_TYPES:
        return "agent"
    return "unknown"


# ── validation — one place, raising ValueError (→ 400) ─────────────────────


def validate_slider(key: str, value: Any) -> int:
    """An int 1..5 for a registry slider, else ValueError."""
    if key not in R.SLIDER_BY_KEY:
        raise ValueError(f"Unknown slider `{key}`. Allowed: {', '.join(R.slider_keys())}.")
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 5:
        raise ValueError(f"Slider `{key}` takes an integer 1–5 or null, not {value!r}.")
    return value


def _lang(tag: Any, where: str) -> str:
    if not isinstance(tag, str) or not R.LANGUAGE_PATTERN.fullmatch(tag):
        raise ValueError(f"{where}: {tag!r} is not a language tag (e.g. de, de-CH).")
    return tag


def _subset(items: Any, allowed: tuple[str, ...], where: str) -> list[str]:
    if not isinstance(items, list):
        raise ValueError(f"{where} must be a list.")
    out: list[str] = []
    for it in items:
        if it not in allowed:
            raise ValueError(f"{where}: unknown value {it!r}. Allowed: {', '.join(allowed)}.")
        if it in out:
            raise ValueError(f"{where}: {it!r} listed twice.")
        out.append(it)
    return out


def validate_practical(key: str, value: Any, source: str) -> Any:
    """The normalised value for a practical key, else ValueError."""
    if key == "length":
        if value not in R.LENGTH_VALUES:
            raise ValueError(f"length must be one of {', '.join(R.LENGTH_VALUES)}.")
        return value
    if key == "language":
        if not isinstance(value, list) or not value:
            raise ValueError("language must be a non-empty ranked list of {lang, comfort} "
                             "(null clears it).")
        if len(value) > R.LANGUAGE_MAX:
            raise ValueError(f"language holds at most {R.LANGUAGE_MAX} languages.")
        out, seen = [], set()
        for item in value:
            if not isinstance(item, dict) or set(item) - {"lang", "comfort"}:
                raise ValueError("each language item is {lang, comfort}.")
            lang = _lang(item.get("lang"), "language")
            if lang.lower() in seen:
                raise ValueError(f"language: {lang!r} listed twice.")
            seen.add(lang.lower())
            if item.get("comfort") not in R.LANGUAGE_COMFORT_VALUES:
                raise ValueError(f"language comfort must be one of "
                                 f"{', '.join(R.LANGUAGE_COMFORT_VALUES)}.")
            out.append({"lang": lang, "comfort": item["comfort"]})
        return out
    if key == "address_form":
        if not isinstance(value, dict) or not value:
            raise ValueError("address_form must be a non-empty {lang: formal|informal} "
                             "object (null clears it).")
        out_af: dict[str, str] = {}
        for lang, form in value.items():
            _lang(lang, "address_form")
            if form not in R.ADDRESS_FORM_VALUES:
                raise ValueError(f"address_form for {lang} must be one of "
                                 f"{', '.join(R.ADDRESS_FORM_VALUES)}.")
            out_af[lang] = form
        return out_af
    if key == "formats":
        if not isinstance(value, dict) or set(value) - {"preferred", "never", "required"}:
            raise ValueError("formats is {preferred: [...], never: [...], required: [...]}.")
        lists = {k: _subset(value.get(k) or [], R.FORMATS, f"formats.{k}")
                 for k in ("preferred", "never", "required")}
        seen: dict[str, str] = {}
        for k, items in lists.items():
            for m in items:
                if m in seen:
                    raise ValueError(f"formats: {m} is both {seen[m]} and {k}.")
                seen[m] = k
        if not seen:
            raise ValueError("formats is empty — send null to clear it.")
        return lists
    if key == "access_needs":
        # r3 §2: self-stated only, with explicit consent. An owner's view or an
        # observation about someone's access needs is a health inference.
        if source != "stated":
            raise ValueError("access_needs are self-stated only: source must be 'stated'.")
        if not isinstance(value, dict) or set(value) - {"needs", "consent"}:
            raise ValueError("access_needs is {needs: [...], consent: true}.")
        if value.get("consent") is not True:
            raise ValueError("access_needs require consent: true — the person's explicit "
                             "consent to store them.")
        needs = _subset(value.get("needs"), R.ACCESS_NEED_VALUES, "access_needs.needs")
        if not needs:
            raise ValueError("access_needs.needs is empty — send null to clear it.")
        return {"needs": needs, "consent": True}
    if key == "presentation":
        return validate_presentation(value, source=source)
    raise ValueError(f"Unknown practical key `{key}`. Allowed: {', '.join(R.PRACTICAL_KEYS)}.")


#: Who may author a self-stated value: the person (self-form) or the owner
#: relaying what the person told them. An agent never claims "they said".
_STATED_BY: frozenset[str] = frozenset({"self", "owner"})


def _self_stated_only(modality: Any) -> str:
    return (f"presentation.modality {modality!r} is self-stated only: source must be "
            "'stated' (the person said it) — like the access need it re-expresses.")


def validate_presentation(value: Any, *, source: str) -> dict[str, Any]:
    """The normalised presentation value, else ValueError. ONE validator for
    the owner (user_profile.presentation) and every person.

    ``source`` is required. How someone takes in information is observable
    (DP07), so most of it is open to every source — except a modality in
    R.PRESENTATION_SELF_STATED_MODALITIES ("audio"), which re-expresses the
    consent-gated access need audio_version and is accepted only from
    source ``stated`` (owner decision 2026-11-18). The owner's own profile
    passes ``stated``: the owner is the person."""
    if not isinstance(value, dict) or set(value) - set(R.PRESENTATION_KEYS):
        raise ValueError("presentation is {modality?: "
                         f"{'|'.join(R.PRESENTATION_MODALITY_VALUES)}, "
                         "decide_by_seeing?: [...]}.")
    out: dict[str, Any] = {}
    modality = value.get("modality")
    if modality is not None:
        if modality not in R.PRESENTATION_MODALITY_VALUES:
            raise ValueError("presentation.modality must be one of "
                             f"{', '.join(R.PRESENTATION_MODALITY_VALUES)}.")
        if modality in R.PRESENTATION_SELF_STATED_MODALITIES and source != "stated":
            raise ValueError(_self_stated_only(modality))
        out["modality"] = modality
    kinds = value.get("decide_by_seeing")
    if kinds is not None:
        kinds = _subset(kinds, R.DECISION_KIND_VALUES, "presentation.decide_by_seeing")
        if not kinds:
            raise ValueError("presentation.decide_by_seeing is empty — leave it out instead.")
        out["decide_by_seeing"] = kinds
    if not out:
        raise ValueError("presentation is empty — send null to clear it.")
    return out


# ── lens ───────────────────────────────────────────────────────────────────


def _person_hats(db, person_id: str) -> dict[str, dict]:
    return {r["id"]: r for r in db.fetchall(
        "SELECT id, role, role_class, is_primary, status FROM affiliations "
        "WHERE person_id = ?", (person_id,))}


def hat_lens(db, person_id: str, lens: str | None) -> str:
    """``lens`` checked against this person's hats; LookupError if it names none."""
    lens = lens or ALL_LENS
    if lens == ALL_LENS:
        return lens
    if lens not in _person_hats(db, person_id):
        raise LookupError(f"Hat not found for this person: {lens}")
    return lens


def _require_person(db, person_id: str) -> None:
    if not db.fetchone("SELECT id FROM persons WHERE id = ?", (person_id,)):
        raise LookupError(f"Person not found: {person_id}")


def _decode(raw: Any) -> Any:
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def encode_value(key: str, value: Any, source: str, lens: str) -> Any:
    """The validated, normalised value for one key, or :data:`NONE`.

    ``NONE`` ("nothing for this hat") is accepted only for a PRACTICAL key on
    a HAT lens: it overrides an 'all' value for that hat. On 'all' the way to
    say nothing is to clear the key (null). A NONE for access_needs follows
    the same self-stated rule as a value.
    """
    if key in R.SLIDER_BY_KEY:
        return validate_slider(key, value)
    if key not in R.PRACTICAL_KEYS:
        raise ValueError(f"Unknown key `{key}`. Sliders: {', '.join(R.slider_keys())}; "
                         f"practical: {', '.join(R.PRACTICAL_KEYS)}.")
    if value == NONE:
        if lens == ALL_LENS:
            raise ValueError(f"`{key}`: \"none\" overrides a value for one hat — on 'all' "
                             "send null to clear it.")
        if key == "access_needs" and source != "stated":
            raise ValueError("access_needs are self-stated only: source must be 'stated'.")
        return NONE
    return validate_practical(key, value, source)


def lens_rows(person_id: str, lens: str = ALL_LENS, *, db=None) -> dict[str, dict]:
    """``{key: {value, source, confidence, updated_at, confirmed_at, writer}}`` for one lens.

    Never raises on data: a lens whose hat is gone yields ``{}``, a row whose
    key left the registry or whose value no longer validates is skipped — a
    stored value must pass the same gate on the way out as on the way in. A
    hat lens may carry :data:`NONE` for a practical key.
    """
    from okuro.db import get_db

    db = db or get_db()
    if lens != ALL_LENS and lens not in _person_hats(db, person_id):
        return {}
    out: dict[str, dict] = {}
    for r in db.fetchall(
            "SELECT key, value, source, confidence, writer, updated_at, confirmed_at "
            "FROM person_profile_values WHERE person_id = ? AND lens = ?",
            (person_id, lens)):
        try:
            # access_needs was only ever written as 'stated'; re-check that.
            value = encode_value(r["key"], _decode(r["value"]), r["source"], lens)
        except ValueError:
            continue
        out[r["key"]] = {"value": value, "source": r["source"], "confidence": r["confidence"],
                         "updated_at": r["updated_at"], "confirmed_at": r["confirmed_at"],
                         "writer": r["writer"]}
    return out


# ── write ──────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Write:
    """One key to set (``value``) or clear (``value is None``)."""

    key: str
    value: Any
    source: str
    confidence: float
    writer: str | None


PERSON_AUTHORED = "person_authored"   # 409 code: a non-self write over the person's own value
STRONGER_SOURCE = "stronger_source"   # 409 code: a lower-rank write over a higher-rank value
OWNER_VALUE_EXISTS = "owner_value_exists"  # 409 code: a capture tool over the owner's value


UNCHANGED = "unchanged"


def same_value_kept(*, same: bool, upgrade: bool, existing_origin: str | None,
                    capture: bool) -> bool:
    """THE same-value rule (class, every writer): the same value from a source
    that is not stronger changes nothing — writer, source, confidence and
    origin stay; re-saving a value never relabels who said it. A capture
    tool's same value changes nothing at ANY rank over a value the owner or
    the person set (owner decision ed15516e) or one from an import the owner
    accepted (decision 92eeb79f; review 9c54fbf5 m1: an identical observed
    answer over an import's your_view trait is "unchanged", not a Replace?
    with the same value on both sides). store.write_values reads it for every
    write; capture_outcome reads it for the import fact accept (an import over
    an import is never an upgrade: both are your_view)."""
    return same and (not upgrade or (capture and existing_origin in _SAME_VALUE_KEPT_ORIGINS))


def capture_refusal(existing_origin: str | None, *, replace: bool = False,
                    incoming_origin: str | None = None, stronger: bool = False) -> str | None:
    """THE no-silent-overwrite rule for a capture tool (owner decision ed15516e)
    — the ONE definition. store.write_values (the survey about a person, an
    accepted import trait) and the import FACT accept (sources, through
    capture_outcome) both read it, so the code string and what ``replace``
    lifts are the same everywhere:

      * the person's own value (origin self) → ``person_authored``; never
        lifted by replace ("Replace yours?" must not replace theirs);
      * a value the owner set (owner, migrated) → ``owner_value_exists``,
        unless ``replace`` (the owner's explicit yes) — at ANY rank: the
        owner's ``observed`` value is still the owner's, and only an explicit
        replace overrides it;
      * the owner's own earlier survey answer (origin about) under a
        STRONGER-ranked survey answer, when the incoming write is a survey
        answer too (``incoming_origin`` about; interview plan c5cd5218 X2,
        critique B2): the owner replacing their own answer — an ``observed``
        answer by a ``your_view`` one — is ``owner_value_exists``, lifted by
        ``replace``. Before this it was ``stronger_source``, which replace
        does not lift, so "Changed" was a dead end. An IMPORT over a survey
        answer is not this case (option A, m2: still ``stronger_source``);
      * a trait from a file/notes import the owner accepted (origin import)
        under the owner's survey or interview answer (``incoming_origin``
        about; owner decision 92eeb79f) → ``owner_value_exists``, lifted by
        ``replace`` — at ANY rank. An import trait is ``your_view``, so the
        answer is never weaker; before this an equal-rank answer replaced it
        silently and an ``observed`` one upgraded over it. An import over an
        import is not this case (the rank rules: the later one replaces);
      * anything else → None: the rank rules decide. An agent or unknown
        value of equal or lower rank is replaced without asking (history
        keeps it); a stronger one, or a stronger survey answer under an
        import, is ``stronger_source``, which replace does not lift.
    """
    if existing_origin == "self":
        return PERSON_AUTHORED
    if existing_origin in OWNER_HELD_ORIGINS:
        return None if replace else OWNER_VALUE_EXISTS
    if stronger and existing_origin == "about" and incoming_origin == "about":
        return None if replace else OWNER_VALUE_EXISTS
    if existing_origin == "import" and incoming_origin == "about":
        return None if replace else OWNER_VALUE_EXISTS
    return None


def capture_outcome(existing_origin: str | None, *, same: bool, replace: bool = False,
                    upgrade: bool = False) -> str | None:
    """The outcome of a capture-tool write over an existing value, from the two
    rules above: ``unchanged`` (same_value_kept — write nothing, keep the
    origin), a refusal code (capture_refusal), or None (write it). ``None``
    for ``existing_origin`` means nothing is there: write."""
    if existing_origin is None:
        return None
    if same_value_kept(same=same, upgrade=upgrade, existing_origin=existing_origin,
                       capture=True):
        return UNCHANGED
    return capture_refusal(existing_origin, replace=replace)


def capture_conflict(key: str, lens: str | None, reason: str, *, existing_source: Any,
                     existing_writer: str | None, existing_origin: str | None,
                     existing_value: Any, new_value: Any) -> dict[str, Any]:
    """One conflict entry of a capture-tool refusal, with BOTH values — the
    card says "Yours: X · Import: Y · Replace yours?"."""
    return {"key": key, "lens": lens, "reason": reason, "existing_source": existing_source,
            "existing_writer": existing_writer, "existing_origin": existing_origin,
            "existing_value": existing_value, "new_value": new_value}


class ProvenanceConflict(ValueError):
    """A lower-rank write over a higher-rank value, a non-self write over a
    value the person wrote themselves, or a capture tool's write over a value
    the owner set, without override (→ 409).

    ``detail`` is the API's 409 body: the message plus, per key, the source
    and writer of what is there now. An owner_value_exists entry also carries
    both values (``existing_value``, ``new_value``) and ``existing_origin``, so
    the card can say "Yours: X · Import: Y · Replace yours?".
    """

    status_code = 409

    def __init__(self, conflicts: list[dict[str, Any]]):
        self.conflicts = conflicts
        names = ", ".join(f"{c['key']} ({c['existing_source']})" for c in conflicts)
        reasons = {c.get("reason") for c in conflicts}
        if PERSON_AUTHORED in reasons:
            code = PERSON_AUTHORED
            message = (f"Replace what they said? {names} was written by the person themselves. "
                       "Resend with override: true to replace it.")
        elif OWNER_VALUE_EXISTS in reasons:
            code = OWNER_VALUE_EXISTS
            message = (f"Replace yours? {names} is a value you set or accepted from an import. "
                       "Resend with replace: true to replace it.")
        else:
            code = STRONGER_SOURCE
            message = (f"Replace what is there? {names} came from a stronger source than this "
                       "write. Resend with override: true to replace it.")
        self.detail = {"code": code, "message": message, "conflicts": conflicts}
        super().__init__(message)


def _refuse_unstated_presentation(w: Write) -> None:
    """The self-stated rule at THE write sink, so it binds every writer: one
    that builds a Write without encode_value (survey_about, comm_needs,
    migrate_v1), and an agent claiming source ``stated`` — a self-stated
    value is authored by the person or relayed by the owner, never an agent."""
    if w.key != "presentation" or not isinstance(w.value, dict):
        return
    modality = w.value.get("modality")
    if modality in R.PRESENTATION_SELF_STATED_MODALITIES and (
            w.source != "stated" or origin_of(w.source, w.writer) not in _STATED_BY):
        raise ValueError(_self_stated_only(modality))


def _confidence(source: str, confidence: float | None) -> float:
    if confidence is None:
        if source not in DEFAULT_CONFIDENCE:
            raise ValueError(f"source `{source}` carries its own confidence; pass it.")
        confidence = DEFAULT_CONFIDENCE[source]
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) \
            or not 0.0 <= confidence <= 1.0:
        raise ValueError("confidence must be a number between 0 and 1.")
    return float(confidence)


def write_values(
    person_id: str,
    lens: str | None,
    writes: list[Write],
    *,
    override: bool = False,
    migration: bool = False,
    replace_owner: bool = False,
    replaced: dict[str, dict[str, Any]] | None = None,
) -> dict[str, str]:
    """Apply ``writes`` to (person, lens) in ONE transaction. Returns
    ``{key: outcome}``.

    ``replaced`` (optional, filled in): for every key this call WROTE over an
    existing row, that row as it was — ``{value (stored JSON text), source,
    confidence, writer, updated_at, confirmed_at}``, read inside the transaction. An
    accepted import keeps it so Remove can restore it (delta review 2 DD1).

    Rules, all decided inside the transaction (BEGIN IMMEDIATE), so a
    concurrent writer cannot slip between check and write:
      * provenance rank (lead ruling M9): stated = v1_survey > observed >
        your_view = v1_manual. A lower-rank set or clear over a higher-rank
        value raises :class:`ProvenanceConflict` for the WHOLE request unless
        ``override``.
      * the store rule: the same value from a source that is not stronger is
        a no-op ("unchanged") for every writer — the provenance (writer,
        source, confidence, origin) is never relabelled.
      * G2, the self guard: a value the person wrote (``person_authored``:
        writer ``self:*`` or source v1_survey) is never replaced or cleared
        by another writer without ``override`` — 409 ``person_authored``,
        even at equal rank.
      * NO SILENT OVERWRITE (owner decision ed15516e, class scope,
        :func:`capture_refusal`): a capture tool's write (origin in
        :data:`CAPTURE_ORIGINS` — the survey about a person, an accepted
        import) over a value of origin owner or migrated is refused — 409
        ``owner_value_exists`` — at ANY rank, unless ``replace_owner`` (the
        owner's explicit "Replace yours?") or ``override``. ``replace_owner``
        lifts the owner's value whatever its rank (an owner ``observed`` value
        under an import ``your_view`` included); it never lifts what the person
        wrote (``person_authored``) or a stronger value of another origin
        (``stronger_source``). The owner's survey/interview answer over an
        accepted import's trait asks the same way, at any rank (decision
        92eeb79f); one import over another does not. The same value from a
        capture tool is "unchanged" at any rank (:func:`same_value_kept`), so
        an identical import or survey answer never relabels the owner's (or
        the person's) value as its own.
      * every change appends a person_profile_history row (old → new,
        ``<source>@<writer>``, ``+override`` when it replaced a stronger one).
      * ``migration``: insert-only. A key already in profile_v2_migrated is
        never written again ("migrated_before" — a value the owner cleared
        stays cleared); an existing value is kept ("existed"); either way the
        key is recorded as handled.
    Outcomes: written · cleared · unchanged · inserted · existed · migrated_before.
    """
    from okuro.db import get_db
    from okuro.peer.persons import refuse_unattributed_write
    from okuro.peer.relations import require_active_person
    from okuro.peer.sources import record_history

    db = get_db()
    _require_person(db, person_id)
    require_active_person(db, person_id)
    lens = hat_lens(db, person_id, lens)
    for w in writes:
        refusal = refuse_unattributed_write(person_id, w.writer)
        if refusal:
            raise ValueError(refusal)
        _refuse_unstated_presentation(w)

    outcomes: dict[str, str] = {}
    with db.write():
        c = db.conn
        current = {r["key"]: dict(r) for r in c.execute(
            "SELECT key, value, source, writer, confidence, updated_at, confirmed_at "
            "FROM person_profile_values WHERE person_id = ? AND lens = ?",
            (person_id, lens)).fetchall()}
        migrated = set()
        if migration:
            migrated = {r["key"] for r in c.execute(
                "SELECT key FROM profile_v2_migrated WHERE person_id = ? AND lens = ?",
                (person_id, lens)).fetchall()}

        conflicts: list[dict[str, Any]] = []
        plan: list[tuple[Write, dict | None, bool]] = []
        for w in writes:
            old = current.get(w.key)
            new_json = None if w.value is None else json.dumps(
                w.value, ensure_ascii=False, sort_keys=True)
            if migration:
                if w.key in migrated:
                    outcomes[w.key] = "migrated_before"
                elif old is not None:
                    outcomes[w.key] = "existed"
                else:
                    plan.append((w, old, False))
                continue
            if old is None and w.value is None:
                outcomes[w.key] = "unchanged"
                continue
            same = old is not None and old["value"] == new_json
            upgrade = old is not None and SOURCE_RANK[w.source] > SOURCE_RANK[old["source"]]
            old_origin = origin_of(old["source"], old["writer"]) if old is not None else None
            new_origin = origin_of(w.source, w.writer)
            capture = new_origin in CAPTURE_ORIGINS
            if same_value_kept(same=same, upgrade=upgrade, existing_origin=old_origin,
                               capture=capture):
                # THE STORE RULE (same_value_kept, class, every writer and the
                # import fact accept alike): nothing is relabelled.
                outcomes[w.key] = UNCHANGED
                continue
            stronger = old is not None and SOURCE_RANK[old["source"]] > SOURCE_RANK[w.source]
            # G2: what the person wrote themselves is replaced or cleared only
            # by the person, or on an explicit override.
            authored = old is not None and person_authored(old["source"], old["writer"]) \
                and not person_authored(w.source, w.writer)
            captured = (capture_refusal(old_origin, incoming_origin=new_origin, stronger=stronger)
                        if capture and old is not None else None)
            if authored:
                reason = PERSON_AUTHORED
            elif captured:
                reason = captured
            elif stronger:
                reason = STRONGER_SOURCE
            else:
                reason = None
            lifted = override or (reason == OWNER_VALUE_EXISTS and capture_refusal(
                old_origin, replace=replace_owner, incoming_origin=new_origin,
                stronger=stronger) is None)
            if reason and not lifted:
                if capture and reason in (PERSON_AUTHORED, OWNER_VALUE_EXISTS):
                    conflict = capture_conflict(
                        w.key, lens, reason, existing_source=old["source"],
                        existing_writer=old["writer"], existing_origin=old_origin,
                        existing_value=_decode(old["value"]), new_value=w.value)
                else:
                    conflict = {"key": w.key, "lens": lens, "reason": reason,
                                "existing_source": old["source"],
                                "existing_writer": old["writer"]}
                conflicts.append(conflict)
                continue
            plan.append((w, old, bool(reason)))
        if conflicts:
            raise ProvenanceConflict(conflicts)

        for w, old, overrode in plan:
            # History carries value AND source, so a provenance change (the
            # rank the M9 rule reads) is an event even when the value is not.
            old_value = {"value": _decode(old["value"]), "source": old["source"]} if old else None
            new_value = None if w.value is None else {"value": w.value, "source": w.source}
            tag = f"{w.source}@{w.writer or 'unattributed'}" + ("+override" if overrode else "")
            if w.value is None:
                c.execute("DELETE FROM person_profile_values "
                          "WHERE person_id = ? AND lens = ? AND key = ?", (person_id, lens, w.key))
                outcomes[w.key] = "cleared"
            else:
                c.execute(
                    # confirmed_at (migration 274) goes back to NULL on every
                    # write: the write's updated_at is then the newer date, so
                    # coalesce(confirmed_at, updated_at) stays "last said true".
                    """INSERT INTO person_profile_values
                           (person_id, lens, key, value, source, confidence, writer, updated_at,
                            confirmed_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, datetime('now'), NULL)
                       ON CONFLICT (person_id, lens, key) DO UPDATE SET
                           value = excluded.value, source = excluded.source,
                           confidence = excluded.confidence, writer = excluded.writer,
                           updated_at = excluded.updated_at, confirmed_at = NULL""",
                    (person_id, lens, w.key,
                     json.dumps(w.value, ensure_ascii=False, sort_keys=True),
                     w.source, w.confidence, w.writer))
                outcomes[w.key] = "inserted" if migration else "written"
                if replaced is not None and old is not None:
                    replaced[w.key] = {k: old[k] for k in (
                        "value", "source", "confidence", "writer", "updated_at", "confirmed_at")}
            record_history(c, person_id, f"profile_v2.{lens}", axis=w.key,
                           old_value=old_value, new_value=new_value, source=tag)
        if any(old is not None and IMPORT_WRITER_RE.fullmatch(old["writer"] or "")
               for _w, old, _o in plan):
            # A write over an import's value can leave a WITHDRAWN import with
            # nothing to undo: it goes now (delta review 2 DD2, the reaper).
            from okuro.peer.person_imports import reap_withdrawn

            reap_withdrawn(db, person_id=person_id)
        if migration:
            for w in writes:
                if outcomes.get(w.key) in ("inserted", "existed"):
                    c.execute("INSERT INTO profile_v2_migrated (person_id, lens, key, outcome) "
                              "VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING",
                              (person_id, lens, w.key, outcomes[w.key]))
    return outcomes


def put_values(
    person_id: str,
    *,
    lens: str | None = ALL_LENS,
    source: str,
    sliders: Mapping[str, Any] | None = None,
    practical: Mapping[str, Any] | None = None,
    writer: str | None,
    confidence: float | None = None,
    allow_v1_sources: bool = False,
    override: bool = False,
) -> dict[str, str]:
    """Set or clear (``None``) values for (person, lens), one source for all.

    All-or-nothing: every key is validated, and the provenance rule checked,
    before any row is touched (:func:`write_values`).
    """
    allowed = SOURCES if allow_v1_sources else WRITE_SOURCES
    if source not in allowed:
        raise ValueError(f"source must be one of {', '.join(allowed)}.")
    conf = _confidence(source, confidence)
    lens = lens or ALL_LENS
    writes: list[Write] = []
    for key, value in (sliders or {}).items():
        if key not in R.SLIDER_BY_KEY:
            raise ValueError(f"Unknown slider `{key}`. Allowed: {', '.join(R.slider_keys())}.")
        writes.append(Write(key, None if value is None else encode_value(key, value, source, lens),
                            source, conf, writer))
    for key, value in (practical or {}).items():
        if key not in R.PRACTICAL_KEYS:
            raise ValueError(f"Unknown practical key `{key}`. "
                             f"Allowed: {', '.join(R.PRACTICAL_KEYS)}.")
        writes.append(Write(key, None if value is None else encode_value(key, value, source, lens),
                            source, conf, writer))
    return write_values(person_id, lens, writes, override=override)


# ── suggestions — computed at read, never stored ───────────────────────────


def _role_key_for(db, person_id: str, lens: str) -> str | None:
    """The ROLE_DEFAULT_SLIDERS key behind a lens: the hat's role class (else
    its role title); for 'all' the primary hat's, else persons.role."""
    from okuro.peer.cognitive_profile import ROLE_DEFAULT_SLIDERS, resolve_role_key

    def from_hat(h: dict) -> str | None:
        rc = h.get("role_class")
        if rc in ROLE_DEFAULT_SLIDERS and rc != "default":
            return rc
        return resolve_role_key(h.get("role"))

    hats = _person_hats(db, person_id)
    if lens != ALL_LENS:
        return from_hat(hats[lens]) if lens in hats else None
    primary = [h for h in hats.values() if h.get("is_primary")]
    if primary:
        key = from_hat(primary[0])
        if key:
            return key
    row = db.fetchone("SELECT role FROM persons WHERE id = ?", (person_id,))
    return resolve_role_key(row["role"]) if row else None


def suggestions(person_id: str, lens: str = ALL_LENS, *, db=None) -> dict[str, tuple[int, str]]:
    """``{slider: (value, "role:<key>")}`` — the faint chip, one click adopts it.

    The role's v1 vector goes through the registry's v1 origins (polarity
    included). Only axes the role dict actually lists are used — the neutral
    fill would manufacture a 3 — and a 3 is no suggestion (3 = no instruction).
    The v1 axes the registry PROHIBITED (risk_framing, certainty) never
    suggest: the same rule migrate_v1 applies to stored values.
    """
    from okuro.db import get_db
    from okuro.peer.axis_registry import prohibited_axes
    from okuro.peer.cognitive_profile import ROLE_DEFAULT_SLIDERS

    db = db or get_db()
    key = _role_key_for(db, person_id, lens)
    if not key:
        return {}
    banned = prohibited_axes()
    mapped = R.from_v1({a: v for a, v in ROLE_DEFAULT_SLIDERS[key].items() if a not in banned})
    return {k: (v, f"role:{key}") for k, v in mapped.items() if v != 3}


# ── knowledge — read-only view of existing data ────────────────────────────


def knowledge_view(person_id: str, *, db=None) -> list[dict[str, Any]]:
    """``[{area, depth, jargon, mode, source}]`` from persons.cognitive.

    knowledge_areas give depth and jargon; a weak spot gives the mode
    (explain / skip). ``source`` is the field's basis from the provenance
    ledger (knowledge_provenance_for_llm): measured, self-reported,
    extracted or assumed.
    """
    from okuro.db import get_db
    from okuro.peer.cognitive_profile import knowledge_provenance_for_llm

    db = db or get_db()
    row = db.fetchone("SELECT cognitive FROM persons WHERE id = ?", (person_id,))
    cog = _decode(row["cognitive"]) if row and row["cognitive"] else {}
    if not isinstance(cog, dict):
        return []
    prov = knowledge_provenance_for_llm(person_id)

    def basis(field: str) -> str:
        return (prov.get(field) or {}).get("basis") or "assumed"

    weak = {}
    for w in cog.get("weaknesses") or []:
        if isinstance(w, dict) and isinstance(w.get("area"), str) and w["area"].strip():
            weak[w["area"].strip().lower()] = w.get("mode") if w.get("mode") in (
                "explain", "skip") else None
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for a in cog.get("knowledge_areas") or []:
        if not (isinstance(a, dict) and isinstance(a.get("area"), str) and a["area"].strip()):
            continue
        area = a["area"].strip()
        seen.add(area.lower())
        out.append({"area": area, "depth": a.get("depth"), "jargon": a.get("jargon"),
                    "mode": weak.get(area.lower()), "source": basis("knowledge_areas")})
    for w in cog.get("weaknesses") or []:
        if isinstance(w, dict) and isinstance(w.get("area"), str) \
                and w["area"].strip() and w["area"].strip().lower() not in seen:
            out.append({"area": w["area"].strip(), "depth": None, "jargon": None,
                        "mode": weak.get(w["area"].strip().lower()),
                        "source": basis("weaknesses")})
    return out


# ── the API's Profile (contract §4.2) ──────────────────────────────────────


def profile_view(person_id: str, lens: str | None = ALL_LENS) -> dict[str, Any]:
    """The Profile shape for (person, lens). LookupError for a missing person
    or a hat that is not this person's."""
    from okuro.db import get_db
    from okuro.peer.profile_v2 import select

    from okuro.peer.scope import held_out_for

    db = get_db()
    _require_person(db, person_id)
    lens = hat_lens(db, person_id, lens)
    rows = lens_rows(person_id, lens, db=db)
    sugg = suggestions(person_id, lens, db=db)
    held = held_out_for(person_id, db=db)

    def marks(r: Mapping[str, Any]) -> dict[str, Any]:
        # Every value row the owner sees says who authored it and whether
        # the render hold-out keeps it out (frozen shapes §3).
        if not r:
            return {"origin": None, "held_out": False}
        return {"origin": origin_of(r.get("source"), r.get("writer")),
                "held_out": held(r.get("source"), r.get("writer"))}

    sliders: dict[str, dict] = {}
    for key in R.slider_keys():
        r = rows.get(key) or {}
        s = sugg.get(key)
        sliders[key] = {
            "value": r.get("value"), "source": r.get("source"),
            "confidence": r.get("confidence"), "updated_at": r.get("updated_at"),
            "confirmed_at": r.get("confirmed_at"),
            "writer": r.get("writer"), **marks(r),
            "suggestion": s[0] if s else None, "suggestion_source": s[1] if s else None,
        }
    practical = {key: ({**rows[key], **marks(rows[key])} if rows.get(key) else None)
                 for key in R.PRACTICAL_KEYS}
    return {
        "person_id": person_id,
        "lens": lens,
        "sliders": sliders,
        "practical": practical,
        "knowledge": knowledge_view(person_id, db=db),
        "effective": select.effective(person_id, lens, db=db),
    }


__all__ = [
    "ABOUT_WRITER_PREFIX", "AGENT_WRITER", "ALL_LENS", "CHANNEL_WRITERS", "DEFAULT_CONFIDENCE",
    "NONE", "ORIGINS", "OWNER_SIDE", "OWNER_WRITER", "SELF_WRITER_RE", "ABOUT_WRITER_RE",
    "CAPTURE_ORIGINS", "IMPORT_WRITER_PREFIX", "IMPORT_WRITER_RE", "OWNER_HELD_ORIGINS",
    "OWNER_VALUE_EXISTS", "UNCHANGED", "capture_conflict", "capture_outcome", "capture_refusal",
    "same_value_kept",
    "Origin", "PERSON_AUTHORED", "SELF_WRITER_PREFIX", "SOURCES", "SOURCE_CLASS", "SOURCE_RANK",
    "STRONGER_SOURCE", "WEB_WRITER",
    "WRITE_SOURCES", "ProvenanceConflict", "Write", "encode_value", "hat_lens",
    "knowledge_view", "lens_rows", "origin_of", "origin_of_source_row",
    "origin_of_stored_label", "owner_side",
    "person_authored", "profile_view", "source_class_of",
    "put_values", "suggestions", "validate_practical", "validate_presentation",
    "validate_slider", "write_values",
]
