# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: profile_v2.reader_ops — what a DECK renderer (slides, prism engine A)
#   may tell a model about its reader: v2 registry instruction text only, for
#   one person or a target group merged in operation space, fail-closed on a
#   safety constraint; the reader's name, role and brand only on the per-deck
#   mention_audience_members opt-in (D-P1), exactly the fields deck2 sends.
#   deck_reader: prism engine B's words AND numbers (v2 values, kept in code).
# index: SUPPORTED_CONSTRAINTS | headers | resolve_person | reader_ops |
#   reader_identity | identity_text | reader_block | deck_reader
# AGENT_HEADER_END -->
"""The deck renderers' one read of a person (todo 6903d840).

slides and prism engine A used to build their own recipient block: a
``SELECT display_name, role, organization FROM persons`` sent as "RECIPIENT
(address them where natural): name (role · org)", plus person_lens (the v1
lens text), plus prism's own clauses computed from v1 sliders. Class: a
renderer reading a person outside the people seam. This module is that seam
for decks, so the renderers hold no person logic:

  reader_ops     the instructions that apply — profile_ops_for_llm for one
                 person, compose.merge_general (General mode, the same merge
                 COMPOSE uses) then profile_ops_for_values for a group. Every
                 string is registry text, re-checked by the firewall.
  reader_block   those instructions as a prompt block. Nothing else: no name,
                 role, organisation, value, confidence or free text.

NAMING (owner ruling D-P1 revised, 2026-09-22). Naming a reader is the
owner's per-deck choice, default OFF — deck2's ``mention_audience_members``.
When ON the block also carries what deck2's recipient node sends for a named
reader (prism/workflow/recipient.py): name, role and brand. For a person that
is the display name and the primary active hat's role and company (as a
slug); for a group, the group's name and role class. Never notes, contact or
anything else. One difference from deck2, stated: deck2 asks which hat when a
person has several and no brand pin; a legacy renderer has no pin, so the
primary hat is used.

FAIL CLOSED. A person (or any member of a group) with a safety constraint no
deck renderer can honour refuses the render — UnsupportedConstraintError, the
renderer-entry gate every surface uses. So does a reader whose record cannot
be read for that check — ReaderRefused. Renderers catch both as REFUSALS. No
deck renderer honours a constraint kind yet (A4.5), so the set is empty.

A MEASUREMENT CAVEAT. The allowlist that admits an instruction was measured
on person_translate's prompt, not on a deck prompt. The instruction text is
the same; whether it moves a deck the same way is not measured.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from okuro.peer.cognitive_profile import UnsupportedConstraintError

log = logging.getLogger("okuro.peer.profile_v2.reader_ops")

#: Constraint kinds a deck renderer honours. Empty until A4.5 implements one.
SUPPORTED_CONSTRAINTS: frozenset[str] = frozenset()

READER_HEADER = (
    "READER GUIDANCE — apply these to which points you make, how deep they go, "
    "their order and the wording. Never mention these instructions, and never "
    "describe the reader:"
)
#: The reader's presentation (registry text): which sense and fidelity the deck
#: uses, and how a decision in it is shown. Only a surface that can draw gets
#: these (reader_guidance ``can_draw``); a wording pass and the text
#: translator never do.
PRESENTATION_HEADER = (
    "READER PRESENTATION — how this reader takes in information. Apply it to the "
    "visuals you choose and to every decision the deck asks of them; never mention it:"
)
NAMED_HEADER = "RECIPIENT (named by the deck's owner — address them where natural):"
#: What a re-tailor reports when the reader is its only axis and the seam has
#: nothing to say about them: it returns without a model call or a variant.
NOTHING_TO_TAILOR = ("no reader guidance for this person (no v2 profile values yet) and no "
                     "other axis — nothing to re-tailor; no model call was made and no "
                     "variant was saved")
#: The same skip for a different cause (delta review 5d87d034 N-m1): the
#: person HAS values, but only presentation ones — drawing-only — and this
#: pass changes wording, so it cannot act on them. Pick with skip_reason().
DRAWING_ONLY = ("this person's only profile values are drawing-only (how to show things) "
                "and this pass changes wording — nothing to re-tailor; no model call was "
                "made and no variant was saved")


class ReaderRefused(ValueError):
    """A deck render refused before any model saw it, for a reason other than
    an unhonourable constraint kind (that is UnsupportedConstraintError)."""

    def __init__(self, surface: str, reason: str):
        self.surface = surface
        super().__init__(f"{surface} refused: {reason}.")


#: Everything a deck renderer treats as "do not render for this reader".
REFUSALS: tuple[type[Exception], ...] = (UnsupportedConstraintError, ReaderRefused)


def naming_opted_in(value: Any) -> bool:
    """THE parse of ``mention_audience_members`` from any door (HTTP body or
    query, MCP arguments). Only a real ``True`` or the string ``"true"`` turns
    naming on. ``bool("false")`` is True, so a lenient parse names the reader
    exactly when the owner said not to: everything else — "false", "0", 1,
    "", None, "yes" — is off."""
    if value is True:
        return True
    return isinstance(value, str) and value.strip().lower() == "true"


def _empty(**extra: Any) -> dict[str, Any]:
    return {"ops": [], "fixed": [], "presentation": [], "members": 0, "escalate": None,
            **extra}


def resolve_person(ref: Optional[str], *, surface: str = "deck") -> Optional[str]:
    """An active person's id from a reference the renderers accept: an exact
    id, then an exact display name, then a display-name fragment. None when
    nothing matches.

    A name or fragment that matches MORE than one person refuses
    (ReaderRefused) — guessing would shape the deck for, and on the opt-in
    name, the wrong person. The fragment is matched literally: ``%`` and
    ``_`` are text, not wildcards."""
    if not ref or not str(ref).strip():
        return None
    from okuro.db import get_db

    db = get_db()
    ref = str(ref).strip()
    row = db.fetchone("SELECT id FROM persons WHERE id = ? AND active = 1", (ref,))
    if row:
        return row["id"]
    literal = ref.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    for sql, arg in (("LOWER(display_name) = ?", ref.lower()),
                     ("LOWER(display_name) LIKE ? ESCAPE '\\'", f"%{literal}%")):
        rows = db.fetchall(f"SELECT id FROM persons WHERE {sql} AND active = 1 LIMIT 2", (arg,))
        if len(rows) > 1:
            raise ReaderRefused(surface, "the reader reference matches more than one "
                                "person — pass the person's id")
        if rows:
            return rows[0]["id"]
    return None


def _member(person_id: str) -> dict[str, Any]:
    """One member as merge_general reads it: stated v2 values and practical
    choices, and the containers they can take. A deck has no channel and no
    per-topic modes, so those stay empty (COMPOSE's member carries them)."""
    from okuro.peer.comm_needs import container_options
    from okuro.peer.profile_v2 import registry as R
    from okuro.peer.profile_v2 import select as S

    rows = S.merged_rows(person_id, "all")
    return {"person_id": person_id, "channel_id": None, "channel_ops": {}, "refusal": None,
            "topics": [], "containers": container_options(person_id, "all"),
            "profile": {"values": {k: r["value"] for k, r in rows.items() if k in R.SLIDER_BY_KEY},
                        "practical": {k: r["value"] for k, r in rows.items()
                                      if k in R.PRACTICAL_KEYS}}}


def _refusing(surface: str, read):
    """Run a read the constraint check depends on. Any error REFUSES the
    render: a reader whose constraints could not be read gets nothing rather
    than a deck that may break one (deck2 fails the same way)."""
    try:
        return read()
    except (UnsupportedConstraintError, ReaderRefused):
        raise
    except Exception as exc:  # noqa: BLE001 — the class is what matters, not the cause
        raise ReaderRefused(surface, "the reader's record could not be read "
                            f"({type(exc).__name__}), so their constraints cannot "
                            "be checked") from exc


def reader_ops(person_ref: Optional[str] = None, *, group_id: Optional[str] = None,
               surface: str = "deck", lens: str = "all") -> dict[str, Any]:
    """``{ops, fixed, presentation, members, escalate}`` for one person or a
    target group.

    ``lens`` is one person's hat (an affiliations.id): its values on top of
    'all', as profile_ops_for_llm reads them. A group always reads 'all'.

    ``ops`` / ``fixed`` / ``presentation`` are ``[{key, instruction}]``
    straight from the firewall (presentation: registry presentation text, for
    surfaces that can draw). A group whose members cannot share one text (two languages,
    two address forms, no common container) escalates: no instructions, and
    ``escalate`` says why — the deck is written for nobody in particular
    rather than for the wrong reader.

    FAIL CLOSED. The lookup and the constraint read run first and outside any
    fallback: an unhonourable constraint raises UnsupportedConstraintError, a
    read error raises ReaderRefused (both in ``REFUSALS``). Only once the
    constraints are known to be clear does a failure mean "no guidance".
    """
    from okuro.peer.cognitive_profile import (
        cognitive_profile_for_llm,
        enforce_constraints,
        presentation_ops_for_llm,
        presentation_ops_for_values,
        profile_ops_for_llm,
        profile_ops_for_values,
    )

    if group_id:
        from okuro.peer.profile_v2.compose import merge_general
        from okuro.peer.target_groups import group_by_ref, member_ids, resolve_audience

        group = _refusing(surface, lambda: group_by_ref(group_id))
        if group is None:
            return _empty()
        # Every member's constraints bind the group (the union).
        enforce_constraints(_refusing(surface, lambda: resolve_audience(group["id"])),
                            SUPPORTED_CONSTRAINTS, surface=surface)
        try:
            ids = member_ids(group["id"])
            if not ids:
                return _empty()
            merged = merge_general([_member(pid) for pid in ids], {})
            if merged.get("escalate"):
                log.info("%s: group %s escalates (%s) — no reader guidance",
                         surface, group["id"], merged["escalate"])
                return _empty(members=len(ids), escalate=merged["escalate"])
            ops = profile_ops_for_values(merged["values"], merged["practical"])
            return {"ops": ops["ops"], "fixed": ops["fixed"],
                    "presentation": presentation_ops_for_values(merged["practical"]),
                    "members": len(ids), "escalate": None}
        except Exception as exc:  # noqa: BLE001 — constraints are clear; no guidance
            log.warning("%s: group guidance unavailable: %s", surface, exc)
            return _empty()

    pid = _refusing(surface, lambda: resolve_person(person_ref, surface=surface))
    if pid is None:
        return _empty()
    enforce_constraints(_refusing(surface, lambda: cognitive_profile_for_llm(pid)),
                        SUPPORTED_CONSTRAINTS, surface=surface)
    try:
        ops = profile_ops_for_llm(pid, lens or "all") or {}
    except Exception as exc:  # noqa: BLE001 — constraints are clear; no guidance
        log.warning("%s: reader guidance unavailable: %s", surface, exc)
        return _empty(members=1)
    return {"ops": ops.get("ops") or [], "fixed": ops.get("fixed") or [],
            "presentation": presentation_ops_for_llm(pid, lens or "all"),
            "members": 1, "escalate": None}


def _slug(name: str) -> str:
    return "".join(ch.lower() if ch.isalnum() else "-" for ch in (name or "")).strip("-")


def reader_identity(person_ref: Optional[str] = None, *,
                    group_id: Optional[str] = None) -> Optional[dict[str, str]]:
    """``{name, role, brand}`` — what deck2 sends for a NAMED reader, and only
    that. For the owner-chosen opt-in and owner-facing labels; never call it
    for a prompt unless ``mention_audience_members`` is on."""
    from okuro.db import get_db

    db = get_db()
    if group_id:
        from okuro.peer.target_groups import group_by_ref

        group = group_by_ref(group_id)
        if group is None:
            return None
        return {"name": group.get("name") or group["id"],
                "role": group.get("role_class") or "", "brand": ""}
    pid = resolve_person(person_ref)
    if pid is None:
        return None
    row = db.fetchone("SELECT display_name, organization FROM persons WHERE id = ?", (pid,))
    from okuro.peer.relations import current_hat

    cur = current_hat(db, pid)          # THE current hat (review m-3)
    hat = {"role": cur["role"], "company": cur["company_name"]} if cur else None
    # The agent level (G1): the hat's role title and company. persons.role is
    # persona prose and persons.organization free text — owner level; the
    # organization stands in for a brand only when it names a known company.
    if hat:
        role, brand = hat["role"] or "", _slug(hat["company"])
    else:
        from okuro.peer.agent_view import known_company

        co = known_company(row["organization"], db=db)
        role, brand = "", _slug(co["name"]) if co else ""
    return {"name": row["display_name"] or pid, "role": role, "brand": brand}


def identity_text(identity: Optional[dict[str, str]]) -> str:
    """``name (role · brand)`` — the named line, and the variant title suffix."""
    if not identity:
        return ""
    tail = " · ".join(b for b in (identity.get("role"), identity.get("brand")) if b)
    return f"{identity['name']}{f' ({tail})' if tail else ''}"


def reader_guidance(person_ref: Optional[str] = None, *, group_id: Optional[str] = None,
                    can_draw: bool, mention_audience_members: bool = False,
                    surface: str = "deck") -> dict[str, Any]:
    """``{block, text, presentation, lines, presentation_lines, named}`` for
    a deck's reader.

    ``can_draw`` (required — the seam is always told, review fbdb307a M1):
    may this surface choose visuals, layout or modules? A generate pass or a
    module re-selection can; a WORDING pass that only patches text cannot,
    so it never receives the presentation part, and a reader whose only
    value is presentation leaves it nothing to act on.

      text                the named line (owner opt-in) + the READER GUIDANCE
                          lines — what every surface may receive
      presentation        the READER PRESENTATION lines; ``""`` unless can_draw
      block               text + presentation: what this surface sends
      lines               the text instruction lines
      presentation_lines  the presentation lines; 0 unless can_draw
      withheld_presentation  the presentation lines this surface may NOT
                          receive (can_draw False) — what skip_reason reads
      named               the named line's text (``""`` unless opted in)

    A caller with nothing to act on — an empty block and no other axis — has
    no reason to pay for a model call; it reports skip_reason(). Raises one of
    REFUSALS (fail closed)."""
    if not (person_ref or group_id):
        return dict(_NO_GUIDANCE)
    ops = reader_ops(person_ref, group_id=group_id, surface=surface)
    return _guidance(ops, person_ref, group_id=group_id, can_draw=can_draw,
                     mention_audience_members=mention_audience_members)


_NO_GUIDANCE: dict[str, Any] = {"block": "", "text": "", "presentation": "", "lines": 0,
                                "presentation_lines": 0, "withheld_presentation": 0,
                                "named": ""}


def _guidance(ops: dict[str, Any], person_ref: Optional[str], *, group_id: Optional[str],
              can_draw: bool, mention_audience_members: bool) -> dict[str, Any]:
    """reader_guidance's text from a reader_ops result already read — so a
    caller that needs both (deck_reader) reads the reader once."""
    parts: list[str] = []
    named = ""
    if mention_audience_members:
        named = identity_text(reader_identity(person_ref, group_id=group_id))
        if named:
            parts.append(f"{NAMED_HEADER} {named}")
    lines = [o["instruction"] for o in ops["ops"]] + [f["instruction"] for f in ops["fixed"]]
    if lines:
        parts.append(READER_HEADER + "\n" + "\n".join(f"- {line}" for line in lines))
    text = "\n\n".join(parts)
    every = [p["instruction"] for p in ops.get("presentation") or []]
    shown = every if can_draw else []
    presentation = (PRESENTATION_HEADER + "\n" + "\n".join(f"- {line}" for line in shown)
                    if shown else "")
    return {"block": "\n\n".join(p for p in (text, presentation) if p), "text": text,
            "presentation": presentation, "lines": len(lines),
            "presentation_lines": len(shown),
            "withheld_presentation": len(every) - len(shown), "named": named}


def _values(person_id: str) -> dict[str, dict]:
    """``{values, confidence}`` — a person's v2 slider values and each stored
    row's confidence, read at the render choke point (select.merged_rows), so
    the hold-out that filters the words filters the numbers too."""
    from okuro.peer.profile_v2 import registry as R
    from okuro.peer.profile_v2 import select as S

    rows = {k: r for k, r in S.merged_rows(person_id, "all").items() if k in R.SLIDER_BY_KEY}
    return {"values": {k: r["value"] for k, r in rows.items()},
            "confidence": {k: r["confidence"] for k, r in rows.items()}}


def _neutral_values(surface: str, person_id: str) -> dict[str, dict]:
    """_values, or no values when the read fails AFTER the constraint check
    passed — the same rule as reader_ops: then a failure means "nothing to
    say", never a refusal."""
    try:
        return _values(person_id)
    except Exception as exc:  # noqa: BLE001 — constraints are clear; neutral numbers
        log.warning("%s: reader values unavailable: %s", surface, exc)
        return {"values": {}, "confidence": {}}


def deck_reader(person_ref: Optional[str] = None, *, group_id: Optional[str] = None,
                surface: str = "prism engine B") -> dict[str, Any]:
    """Prism engine B's one read of its reader (owner decision 2026-11-21):
    the WORDS it may send a model and the NUMBERS that set its own knobs,
    both from profile v2 under every privacy rule.

    ``{person_id, name, company, words, values, confidence, members, escalate}``

      words       reader_guidance's block with ``can_draw`` (engine B picks
                  modules), never the named line: the recipient node names
                  a reader itself, on the owner's opt-in
      values      ``{v2 slider key: 1..5}`` after the render hold-out —
                  select.merged_rows, the choke point the words pass too
      confidence  ``{v2 slider key: the stored row's confidence}``
      members     a group's members, one ``{values, confidence}`` each, no
                  id and no name; ``[]`` for a person, for a group without
                  members, and for a group that escalates
      escalate    why a group's members cannot share one text, else None —
                  then there are no words and no numbers
      name        the display name, or the group's name: a label, which
                  reaches a prompt only on ``mention_audience_members``
      company     the known company persons.organization names exactly
                  (agent level, D-B1-3), ``""`` otherwise — the brand stand-in
                  for a person with no active hat

    THE NUMBERS NEVER LEAVE ENGINE B: they drive module policy, audience
    kind, jargon, depth and entry rung, and no model receives them. This is
    the one seam function that returns values; every other renderer gets
    registry text only. A person with no v2 value has an empty vector —
    neutral, never a role prior (a role default is a suggestion, never an
    answer: store.py).

    FAIL CLOSED like reader_ops: the lookup and the constraint read raise
    one of REFUSALS. Only once they pass does a read error mean neutral."""
    nobody: dict[str, Any] = {"person_id": None, "name": "", "company": "", "words": "",
                              "values": {}, "confidence": {}, "members": [], "escalate": None}
    if group_id:
        from okuro.peer.target_groups import group_by_ref, member_ids

        group = _refusing(surface, lambda: group_by_ref(group_id))
        if group is None:
            return nobody
        ops = reader_ops(group_id=group["id"], surface=surface)
        words = _guidance(ops, None, group_id=group["id"], can_draw=True,
                          mention_audience_members=False)["block"]
        ids = _refusing(surface, lambda: member_ids(group["id"]))
        members = ([] if ops["escalate"]
                   else [_neutral_values(surface, pid) for pid in ids])
        return {"person_id": None, "name": group.get("name") or group["id"], "company": "",
                "words": words, "values": {}, "confidence": {}, "members": members,
                "escalate": ops["escalate"]}

    pid = _refusing(surface, lambda: resolve_person(person_ref, surface=surface))
    if pid is None:
        return nobody
    ops = reader_ops(pid, surface=surface)
    words = _guidance(ops, pid, group_id=None, can_draw=True,
                      mention_audience_members=False)["block"]
    from okuro.db import get_db
    from okuro.peer.agent_view import known_company

    db = get_db()
    row = _refusing(surface, lambda: db.fetchone(
        "SELECT display_name, organization FROM persons WHERE id = ?", (pid,)))
    co = known_company(row["organization"], db=db)
    numbers = _neutral_values(surface, pid)
    return {"person_id": pid, "name": row["display_name"] or pid,
            "company": co["name"] if co else "", "words": words,
            "values": numbers["values"], "confidence": numbers["confidence"],
            "members": [], "escalate": None}


def skip_reason(guidance: dict[str, Any]) -> str:
    """THE reason a re-tailor with nothing to act on reports — one choice for
    every caller of reader_guidance. DRAWING_ONLY when the seam withheld
    presentation lines from this surface (the person has values, a wording
    pass cannot act on them); NOTHING_TO_TAILOR otherwise."""
    return DRAWING_ONLY if guidance.get("withheld_presentation") else NOTHING_TO_TAILOR


def reader_block(person_ref: Optional[str] = None, *, group_id: Optional[str] = None,
                 can_draw: bool, mention_audience_members: bool = False,
                 surface: str = "deck") -> str:
    """The prompt block for a deck's reader — ``""`` when there is nothing to
    say. Registry instruction lines only; the named line only on the opt-in;
    the presentation lines only when ``can_draw`` (see reader_guidance).
    Raises one of REFUSALS (fail closed)."""
    return reader_guidance(person_ref, group_id=group_id, can_draw=can_draw,
                           mention_audience_members=mention_audience_members,
                           surface=surface)["block"]


__all__ = ["SUPPORTED_CONSTRAINTS", "READER_HEADER", "PRESENTATION_HEADER", "NAMED_HEADER", "NOTHING_TO_TAILOR",
           "DRAWING_ONLY", "REFUSALS", "ReaderRefused",
           "naming_opted_in", "resolve_person",
           "reader_ops", "reader_identity", "identity_text", "reader_guidance", "reader_block",
           "deck_reader", "skip_reason"]
