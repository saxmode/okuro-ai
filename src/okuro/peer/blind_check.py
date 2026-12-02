# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: peer.blind_check — P3.4's review-is-not-validation pass. Pre-registered
#   A/B between a profile-predicted rewrite and its opposite pole, scored into
#   a T3 confirmation or an axis confidence floor.
# index: ProtocolNotRatified | ratified_protocol_sha | BlindCheckProtocol |
#   parse_protocol_text | axis_readiness |
#   axis_variant_profiles | present_pair | build_pair | judgement_from_choice |
#   score_judgements | record_outcome
# AGENT_HEADER_END -->
"""Blind validation of a cognitive profile — the answer to overtrust.

THE PROBLEM. A profile that has been LOOKED AT reads as a profile that has
been TESTED. Every consumer downstream then treats a self-report as ground
truth, and the system's confidence in itself grows with use rather than with
evidence (Q1 schema research :92, :150 — the "overtrust engine").

THE INSTRUMENT. Take ONE real message. Rewrite it twice: once through the
profile as stored, once with a single axis flipped to its opposite pole.
Everything else — sender profile, prompt, model, the message itself — is held
identical, so a preference is attributable to that axis and nothing else.
Show both unlabelled, in randomised order. Record which one they picked.

TWO RULES THIS MODULE ENFORCES RATHER THAN DOCUMENTS.

*A threshold chosen after seeing results is not a test.* ``n`` and
``agreement_threshold`` have no defaults, and a protocol is refused unless it
carries the id of the artifact they were written into BEFORE the run. There
is no way to call this having decided what counts as success afterwards.

*Disagreement floors, never overwrites.* One preference between two rewrites
is evidence the stored value is wrong. It is NOT evidence of what the right
value is — a person who rejects "jargon=5" has not thereby said "jargon=1".
Writing the opposite pole would be the same overtrust with the sign reversed.
So agreement promotes to T3 (confidence 1.0, value untouched) and
disagreement lowers confidence (value untouched). The value only ever moves
when the person states it.

*The verdict is a count, never a sequence.* Until 2026-09-21 ``n`` and
``agreement_threshold`` were validated and then read by nothing:
``record_outcome`` took one boolean per call and the last call won, so
agree, agree, disagree ended floored although two of three agreed, and the
same answers in another order confirmed the axis. The protocol now comes
from the pre-registered artifact itself (``BlindCheckProtocol.from_artifact``)
and ``record_outcome`` takes all ``n`` judgements at once.

*A pending pre-registration cannot run.* Since 2026-09-22 (ruling PR3) an
agent may WRITE a pre-registration, but only the owner can make it runnable:
``from_artifact`` accepts it once the owner's config names the artifact and
the sha256 of its exact text (``ratified_protocol_sha``), and ``build_pair``
and ``record_outcome`` refuse any protocol without that ratification.

WHAT THIS MODULE DOES NOT DO. It does not send anything to anybody. Producing
the pair and recording an answer are separate calls with a human in between,
and the human-approval gate in PLAN v5 governs whether that human exists yet.
"""

from __future__ import annotations

import hashlib
import json
import random
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Callable, Optional, Sequence

from okuro.peer.axis_registry import axis as axis_spec

# Disagreement floor. Below the 0.6 threshold person_lens uses to call an axis
# unconfirmed, so a rejected axis surfaces as "(prior)" everywhere a prior
# would — which is exactly what it has become.
DISAGREEMENT_CONFIDENCE = 0.4

_NEUTRAL = 3


class ProtocolNotRatified(ValueError):
    """The pre-registration exists and parses, but its owner has not ratified
    this exact text. ``unratified`` carries the parsed protocol so a caller
    can still report readiness — never to run it."""

    def __init__(self, message: str, unratified: "BlindCheckProtocol") -> None:
        super().__init__(message)
        self.unratified = unratified


def ratified_protocol_sha(artifact_id: str) -> Optional[str]:
    """The body sha256 the owner ratified for ``artifact_id``, or None.

    Read from ``~/.okuro/config.yaml`` — the file the owner edits, next to
    the subject approvals (``measure.blind_check.approved_subjects``)::

        measure:
          blind_check:
            ratified_protocols:
              <artifact id>: <sha256 of the body ratified>

    An artifact is immutable, so its text cannot be edited to say
    "ratified"; the record lives beside it and names the exact text by
    hash. Absent or unreadable means nothing is ratified.
    """
    from okuro.db.engine import okuro_home

    path = okuro_home() / "config.yaml"
    if not path.is_file():
        return None
    try:
        import yaml

        data = yaml.safe_load(path.read_text()) or {}
    except Exception:  # noqa: BLE001 — an unreadable config ratifies nothing
        return None
    if not isinstance(data, dict):
        return None
    table = ((data.get("measure") or {}).get("blind_check") or {}).get("ratified_protocols")
    if not isinstance(table, dict):
        return None
    sha = table.get(artifact_id)
    return str(sha).strip().lower() if sha else None


@dataclass(frozen=True)
class BlindCheckProtocol:
    """What counts as success, fixed before any result is visible.

    Every field is required. A default here would be a threshold nobody
    chose, arriving with the authority of one that was.

    ``ratified_sha256`` is the one exception, and it defaults to UNRATIFIED:
    it is the hash of the pre-registration text the owner ratified, set by
    :meth:`from_artifact` only when the owner's record matches the text.
    Nothing that runs the check or writes its outcome accepts a protocol
    without it (ruling PR3, 2026-09-22: a new pre-registration is pending
    the owner's ratification, and pending must mean "cannot run").
    """

    n: int
    agreement_threshold: float
    axes: tuple[str, ...]
    registered_artifact_id: str
    ratified_sha256: str = ""

    def __post_init__(self) -> None:
        if not (self.registered_artifact_id or "").strip():
            raise ValueError(
                "registered_artifact_id is required: write n, the agreement "
                "threshold and the axes into an artifact and pre-register it "
                "BEFORE the run. A threshold chosen after seeing results is "
                "not a test."
            )
        if self.n < 1:
            raise ValueError(f"n must be at least 1, got {self.n}")
        if not 0.0 < self.agreement_threshold <= 1.0:
            raise ValueError(
                f"agreement_threshold must be in (0, 1], got "
                f"{self.agreement_threshold}"
            )
        if len(self.axes) < 3:
            raise ValueError(
                f"P3.4 requires at least 3 consumer-backed axes, got "
                f"{len(self.axes)}: {list(self.axes)}"
            )
        for a in self.axes:
            spec = axis_spec(a)  # raises on an unknown id
            if spec.usage == "prohibited":
                raise ValueError(
                    f"axis {a!r} is usage='prohibited' — it has no consumer, so "
                    "validating it would confirm something nothing reads. "
                    f"Use {spec.deprecated_by!r} instead."
                )

    @property
    def required_agreements(self) -> int:
        """How many of ``n`` judgements must agree — the threshold, applied.

        A threshold is stated to some precision, and the comparison has to
        happen at THAT precision. The registered protocol says "0.67 —
        agreement at 2 of 3", and 2/3 is 0.6667, which is LESS than 0.67: a
        raw ``>=`` would have scored the very outcome the protocol calls a
        pass as a fail. Rounding the observed agreement to the threshold's
        own decimals makes 2 of 3 read as 0.67, which is what the author
        wrote down.
        """
        places = max(0, -Decimal(str(self.agreement_threshold)).as_tuple().exponent)
        for k in range(self.n + 1):
            if round(k / self.n, places) >= self.agreement_threshold:
                return k
        return self.n + 1  # unreachable for a threshold in (0, 1]

    @property
    def ratified(self) -> bool:
        return bool(self.ratified_sha256)

    def require_ratified(self, surface: str) -> None:
        if not self.ratified:
            raise ProtocolNotRatified(
                f"{surface}: pre-registration {self.registered_artifact_id!r} is "
                "not ratified — build it with BlindCheckProtocol.from_artifact "
                "after the owner has recorded the ratification",
                self,
            )

    @classmethod
    def from_artifact(
        cls,
        artifact_id: str,
        *,
        expected_sha256: Optional[str] = None,
        fetch: Optional[Callable[[str], Optional[dict]]] = None,
        ratified: Optional[Callable[[str], Optional[str]]] = None,
    ) -> "BlindCheckProtocol":
        """Read n, threshold and axes FROM the pre-registered artifact.

        The old constructor took the numbers from the caller and checked only
        that an artifact id string was non-empty — any string passed, and
        nothing tied the numbers to what had been registered. Here the
        artifact is the only source, and ``expected_sha256`` pins its body as
        it was on the day it was registered: an edit after the fact is a
        refusal, not a silent new protocol.

        RATIFICATION (2026-09-22). The protocol is accepted only once the
        owner's ratification record (``ratified``, default
        :func:`ratified_protocol_sha`) names this artifact AND the sha256 of
        this exact body. No record, or a record for other text, raises
        :class:`ProtocolNotRatified`. An agent can write a pre-registration;
        only the owner can make it runnable.
        """
        if fetch is None:
            from okuro.sense.artifacts import artifact_get as fetch
        art = fetch(artifact_id)
        if not art or not isinstance(art, dict) or not art.get("body"):
            raise LookupError(
                f"pre-registration artifact {artifact_id!r} not found — a "
                "protocol that cannot be read back is not registered"
            )
        body = art["body"]
        digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
        if expected_sha256 and digest != expected_sha256:
            raise ValueError(
                f"pre-registration artifact {artifact_id!r} changed after "
                f"registration (sha256 {digest[:12]} != pinned "
                f"{expected_sha256[:12]}) — a protocol edited after the fact "
                "is not the protocol that was registered"
            )
        fields = parse_protocol_text(body)
        full_id = art.get("id") or artifact_id
        lookup = ratified or ratified_protocol_sha
        recorded = lookup(full_id) or (lookup(artifact_id) if artifact_id != full_id else None)
        if recorded != digest:
            pending = cls(registered_artifact_id=full_id, **fields)
            raise ProtocolNotRatified(
                f"pre-registration {full_id!r} is PENDING the owner's ratification"
                + (f" (the record names sha256 {recorded[:12]}, this text is "
                   f"{digest[:12]} — a record for other text ratifies nothing)"
                   if recorded else "")
                + f". To ratify this text, the owner adds `{full_id}: {digest}` "
                "under measure.blind_check.ratified_protocols in ~/.okuro/config.yaml",
                pending,
            )
        return cls(registered_artifact_id=full_id, ratified_sha256=digest, **fields)


_N_ROW = re.compile(r"^\|\s*`n`\s*\|\s*(\d+)\b", re.M)
_THRESHOLD_ROW = re.compile(
    r"^\|\s*`agreement_threshold`\s*\|\s*([0-9]*\.?[0-9]+)([^|]*)\|", re.M
)
_AXES_ROW = re.compile(r"^\|\s*`axes`\s*\|([^\n]*)\|", re.M)
_K_OF_N = re.compile(r"(\d+)\s+of\s+(\d+)")


def parse_protocol_text(body: str) -> dict[str, Any]:
    """``{n, agreement_threshold, axes}`` from a registered protocol table.

    Every field must be stated. A missing one is a refusal, never a default:
    a guessed ``n`` is a threshold nobody chose. When the threshold row also
    says "k of n" in words, the two must agree — a registration that says
    0.67 and "3 of 3" in the same line has not decided what it means.
    """
    n_m = _N_ROW.search(body or "")
    t_m = _THRESHOLD_ROW.search(body or "")
    a_m = _AXES_ROW.search(body or "")
    missing = [name for name, m in (("n", n_m), ("agreement_threshold", t_m),
                                    ("axes", a_m)) if not m]
    if missing:
        raise ValueError(
            f"pre-registration does not state {', '.join(missing)} — refusing "
            "to guess a protocol field"
        )
    n = int(n_m.group(1))
    threshold = float(t_m.group(1))
    axes = tuple(re.findall(r"`([a-z_]+)`", a_m.group(1)))
    words = _K_OF_N.search(t_m.group(2))
    if words and int(words.group(2)) == n:
        probe = BlindCheckProtocol(n=n, agreement_threshold=threshold,
                                   axes=axes, registered_artifact_id="parse")
        if probe.required_agreements != int(words.group(1)):
            raise ValueError(
                f"pre-registration is self-contradictory: threshold {threshold} "
                f"means {probe.required_agreements} of {n}, the text says "
                f"{words.group(1)} of {words.group(2)}"
            )
    return {"n": n, "agreement_threshold": threshold, "axes": axes}


def _stored_cognitive(person_id: str) -> tuple[dict[str, int], dict[str, Any]]:
    """``(sliders, slider_provenance)`` exactly as stored."""
    from okuro.db import get_db

    row = get_db().fetchone(
        "SELECT cognitive FROM persons WHERE id = ?", (person_id,)
    )
    if not row or not row["cognitive"]:
        raise LookupError(f"Person not found or has no profile: {person_id}")
    try:
        cog = json.loads(row["cognitive"]) or {}
    except (TypeError, json.JSONDecodeError):
        cog = {}
    prov = cog.get("slider_provenance")
    return dict(cog.get("sliders") or {}), dict(prov) if isinstance(prov, dict) else {}


def axis_readiness(person_id: str, axis: str) -> Optional[str]:
    """``None`` when ``axis`` can be blind-checked for this person, else WHY not.

    Four refusals, each a test that could not fail honestly:

    * UNMEASURED — no stored value, so there is no prediction to validate;
    * NO PROVENANCE — a value nobody recorded a source for. It may be a
      default someone typed; the check would validate whoever typed it;
    * UNCONFIRMED — a prior (role/seniority, or decayed past the window) sits
      below ``PRIOR_CONFIDENCE_THRESHOLD``, the same line person_lens uses to
      call an axis unconfirmed. The person never said it;
    * NEUTRAL — stored at 3, whose opposite pole is also 3, so the two
      variants would be identical and the answer a coin toss.
    """
    from okuro.peer.cognitive_profile import (
        PRIOR_CONFIDENCE_THRESHOLD,
        decay_confidence,
    )

    axis_spec(axis)
    sliders, prov = _stored_cognitive(person_id)
    if axis not in sliders:
        return (
            f"axis {axis!r} is not measured for {person_id} — there is no "
            "prediction to validate. Acquire it first (P3.1/P3.3)."
        )
    entry = prov.get(axis)
    if not isinstance(entry, dict):
        return (
            f"axis {axis!r} has a value but no recorded source for {person_id} "
            "— a value nobody can account for is not a prediction the person "
            "made"
        )
    confidence = decay_confidence(entry.get("confidence", 0.0), entry.get("updated_at"))
    if confidence < PRIOR_CONFIDENCE_THRESHOLD:
        return (
            f"axis {axis!r} is unconfirmed for {person_id} (source="
            f"{entry.get('source')!r}, confidence {confidence:.2f} < "
            f"{PRIOR_CONFIDENCE_THRESHOLD}) — a prior is not something the "
            "person said"
        )
    if int(sliders[axis]) == _NEUTRAL:
        return (
            f"axis {axis!r} is stored at the neutral {_NEUTRAL}; its opposite "
            "pole is also 3, so the two variants carry no contrast and the "
            "answer would measure nothing."
        )
    return None


def _stored_sliders(person_id: str) -> dict[str, int]:
    """The sliders as STORED — not the projection.

    ``cognitive_profile_for_llm`` neutral-fills every unmeasured axis, so it
    cannot answer "did the profile actually predict this?". A blind check run
    against a manufactured neutral would be testing the default, not the
    person.
    """
    from okuro.db import get_db

    row = get_db().fetchone(
        "SELECT cognitive FROM persons WHERE id = ?", (person_id,)
    )
    if not row or not row["cognitive"]:
        raise LookupError(f"Person not found or has no profile: {person_id}")
    try:
        cog = json.loads(row["cognitive"])
    except (TypeError, json.JSONDecodeError):
        cog = {}
    return dict((cog or {}).get("sliders") or {})


def axis_variant_profiles(
    person_id: str, axis: str
) -> tuple[dict[str, int], dict[str, int]]:
    """``(predicted, opposite)`` slider vectors differing on ``axis`` alone.

    Holding every other axis identical is what makes a preference
    attributable. Refused whenever :func:`axis_readiness` names a reason —
    unmeasured, unaccounted-for, unconfirmed or neutral — because each of
    those produces a test that cannot fail honestly.
    """
    reason = axis_readiness(person_id, axis)
    if reason:
        raise ValueError(reason)
    sliders = _stored_sliders(person_id)
    value = int(sliders[axis])
    predicted = dict(sliders)
    opposite = dict(sliders)
    opposite[axis] = 6 - value
    return predicted, opposite


def present_pair(
    predicted_text: str, opposite_text: str, seed: int | None = None
) -> dict[str, Any]:
    """Randomise which variant is shown first and return the key separately.

    ``options`` alone carries no hint of which is which — that is the point of
    "blind". ``predicted_key`` comes back so the CALLER can score the answer
    afterwards, which is a different moment from showing it. A fixed order
    would measure position rather than content.
    """
    rng = random.Random(seed)
    predicted_first = rng.random() < 0.5
    if predicted_first:
        options = {"A": predicted_text, "B": opposite_text}
        predicted_key = "A"
    else:
        options = {"A": opposite_text, "B": predicted_text}
        predicted_key = "B"
    return {"options": options, "predicted_key": predicted_key}


def build_pair(
    person_id: str,
    message: str,
    axis: str,
    protocol: BlindCheckProtocol,
    seed: int | None = None,
    provider: str | None = None,
) -> dict[str, Any]:
    """Rewrite ``message`` twice through translate's own prompt builder.

    Reuses ``translate._compose_prompt`` rather than composing a second
    prompt, so the only difference between the variants is the one axis. A
    bespoke prompt here would silently make this a test of the prompt.

    Never raises on a bridge failure — returns ``success=False`` so a failed
    generation is visibly a failed generation and not a null preference.
    """
    protocol.require_ratified("blind_check.build_pair")
    if axis not in protocol.axes:
        raise ValueError(
            f"axis {axis!r} is not in the pre-registered protocol "
            f"{list(protocol.axes)}"
        )
    from okuro.bridge.isolated import invoke_isolated
    from okuro.peer.cognitive_profile import cognitive_profile_for_llm
    from okuro.peer.translate import TRANSLATOR_SYSTEM, _compose_prompt
    from okuro.yu.profile import get_profile_raw

    from okuro.peer.cognitive_profile import enforce_constraints
    from okuro.peer.translate import SUPPORTED_CONSTRAINTS

    predicted, opposite = axis_variant_profiles(person_id, axis)
    projection = cognitive_profile_for_llm(person_id)
    # Both variants go through translate's prompt, so they can honour exactly
    # what translate can. A recipient's safety constraint that prompt cannot
    # carry refuses the pair BEFORE any model sees it — the same fail-closed
    # gate every other renderer for a person calls.
    enforce_constraints(projection, SUPPORTED_CONSTRAINTS, surface="blind_check.build_pair")
    user_profile = get_profile_raw() or {}

    texts: list[str] = []
    for sliders in (predicted, opposite):
        variant = dict(projection)
        variant["sliders"] = sliders
        prompt = _compose_prompt(user_profile, variant, message, None)
        result = invoke_isolated(prompt, system_prompt=TRANSLATOR_SYSTEM,
                                 capability="translate", provider=provider)
        if not result.get("success"):
            return {
                "success": False,
                "axis": axis,
                "error": result.get("error") or "bridge returned no output",
            }
        texts.append((result.get("output") or "").strip())

    pair = present_pair(texts[0], texts[1], seed=seed)
    return {
        "success": True,
        "person_id": person_id,
        "axis": axis,
        "protocol_artifact": protocol.registered_artifact_id,
        **pair,
    }


def judgement_from_choice(choice: str, predicted_key: str) -> bool:
    """One judgement: did the person pick the profile-predicted variant?"""
    c = (choice or "").strip().upper()
    if c not in ("A", "B"):
        raise ValueError(f"a choice is 'A' or 'B', got {choice!r}")
    return c == (predicted_key or "").strip().upper()


def score_judgements(
    judgements: Sequence[bool], protocol: BlindCheckProtocol
) -> dict[str, Any]:
    """The axis verdict from ALL ``n`` judgements — a count, so order cannot
    matter.

    Exactly ``n`` or a refusal. Fewer is a run stopped early; more is a run
    extended until it came out right. Neither is the protocol that was
    registered.
    """
    js = [bool(j) for j in judgements]
    if len(js) != protocol.n:
        raise ValueError(
            f"the protocol registered n={protocol.n} judgements per axis, got "
            f"{len(js)} — a partial or extended run is not a result"
        )
    agreements = sum(js)
    required = protocol.required_agreements
    return {
        "n": protocol.n,
        "agreements": agreements,
        "required": required,
        "agreement": round(agreements / protocol.n, 4),
        "threshold": protocol.agreement_threshold,
        "confirmed": agreements >= required,
    }


def record_outcome(
    person_id: str,
    axis: str,
    *,
    judgements: Sequence[bool],
    protocol: BlindCheckProtocol,
) -> dict[str, Any]:
    """Promote to T3 on a confirmed verdict, floor confidence otherwise.

    Takes all ``n`` judgements in one call and scores them with
    :func:`score_judgements`. The per-call boolean this replaced made the
    outcome depend on the ORDER the answers arrived in.

    THE VALUE IS NEVER WRITTEN by either branch. Agreement means the stored
    value survived a test it could have failed, which is a statement about
    confidence, not about the number. Disagreement means the number is
    suspect, and one A/B round does not identify the replacement.

    Both branches write a ledger row, so "why is this axis at 1.0" and "why
    did this axis lose confidence" are answerable from person_sources rather
    than from memory.

    The only T3 writer, so it refuses an unratified protocol before it
    reads anything: a pending pre-registration cannot confirm an axis.
    """
    protocol.require_ratified("blind_check.record_outcome")
    if axis not in protocol.axes:
        raise ValueError(
            f"axis {axis!r} is not in the pre-registered protocol "
            f"{list(protocol.axes)} — scoring an unlisted axis after the fact "
            "is p-hacking, not validation."
        )
    verdict = score_judgements(judgements, protocol)
    agreed = verdict["confirmed"]
    from okuro.db import get_db
    from okuro.peer.sources import record_applied_value

    db = get_db()
    row = db.fetchone("SELECT cognitive FROM persons WHERE id = ?", (person_id,))
    if not row:
        raise LookupError(f"Person not found: {person_id}")
    try:
        cog = json.loads(row["cognitive"] or "{}") or {}
    except (TypeError, json.JSONDecodeError):
        cog = {}
    sliders = dict(cog.get("sliders") or {})
    if axis not in sliders:
        raise ValueError(f"axis {axis!r} is not measured for {person_id}")
    value = int(sliders[axis])

    prov = dict(cog.get("slider_provenance") or {})
    entry = dict(prov.get(axis) or {}) if isinstance(prov.get(axis), dict) else {}
    current = float(entry.get("confidence", 0.8))

    if agreed:
        confidence = 1.0
        tier = "T3"
    else:
        # Monotone downward: a second disagreement must not RAISE confidence
        # back to the floor from something already lower.
        confidence = min(current, DISAGREEMENT_CONFIDENCE)
        tier = "T0"

    entry.update({
        "value": value,
        "confidence": confidence,
        "source": "blind_check",
        "tier": tier,
        "protocol": protocol.registered_artifact_id,
    })
    prov[axis] = entry
    cog["slider_provenance"] = prov
    # sliders untouched — deliberately, in both branches.
    db.execute(
        "UPDATE persons SET cognitive = ?, updated_at = datetime('now') WHERE id = ?",
        (json.dumps(cog), person_id),
    )
    record_applied_value(
        db,
        person_id,
        "cognitive.sliders",
        value,
        # T3 — the person answered a question they could have answered the
        # other way. That is a different kind of evidence from "someone typed
        # it" (manual, T0), and the ledger says so.
        source_type="negotiated",
        source_ref=f"blind_check:{protocol.registered_artifact_id}",
        confidence=confidence,
        axis=axis,
    )
    db.conn.commit()

    return {
        "person_id": person_id,
        "axis": axis,
        "agreed": agreed,
        "verdict": verdict,
        "tier": tier,
        "value": value,
        "confidence": confidence,
    }


__all__ = [
    "BlindCheckProtocol",
    "DISAGREEMENT_CONFIDENCE",
    "ProtocolNotRatified",
    "axis_readiness",
    "axis_variant_profiles",
    "build_pair",
    "judgement_from_choice",
    "parse_protocol_text",
    "present_pair",
    "ratified_protocol_sha",
    "record_outcome",
    "score_judgements",
]
