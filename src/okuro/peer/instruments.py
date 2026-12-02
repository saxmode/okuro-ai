# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: peer.instruments — the OPTIONAL validated-questionnaire module.
#   Published short forms (NCS-6, REI-40) scored by their published method.
#   Structure and scoring ship here; the item TEXTS load from a licensed
#   pack in the user's own store, because their licence does not allow
#   bundling them in this package.
# index: CONF_VALIDATED | Instrument | INSTRUMENTS | response_id |
#   InstrumentPack | available_packs | score_instruments
# AGENT_HEADER_END -->
"""Validated questionnaires, administered verbatim and scored as published.

WHY A MODULE AT ALL. The survey core asks one card per construct, and one
card is a proxy, not an instrument (ruling PR2, 2026-09-22 — the core stores
those cards at 0.75). The instruments the constructs are defined by exist as
short forms with published items, keying and reliability. This module is
where they are asked word for word, for a respondent who agrees to the
longer version.

WHY THE ITEM TEXTS ARE NOT IN THIS FILE. Checked 2026-09-22, evidence
artifact 56760b36 (okuro-people):

* NCS-6 — the article (Coelho, Hanel & Wolf 2020) is CC BY 4.0, but its six
  items are items of the NCS-18 (Cacioppo, Petty & Kao 1984), whose authors
  keep copyright and state "nonprofit educational use only" (per the Center
  of Inquiry, Wabash College). CC BY on the article cannot relicense them.
* REI-40 — Pacini & Epstein 1999 is an APA journal article. The only
  permission statements found are third-party ones covering research use
  with citation. No author statement covers redistribution in software.

So bundling the texts in an Apache-2.0 package is not established. What
ships is everything that is NOT the protected wording: which items exist,
which are reverse-keyed, the response scale, the scoring rule and the
confidence it earns. The words arrive in a pack the owner supplies under a
licence they hold, in their own store — the same split as the recorded
review failures in ``peer.survey_i18n`` (the user's data, not okuro's).

NO LLM TRANSLATION, EVER. No validated German, French or Italian NCS-6
exists, and the German and French REI versions found are not openly
licensed. A pack must declare ``"validated": true`` — an unvalidated
translation of a validated instrument is not that instrument, and scoring it
at the validated confidence would be the exact overtrust PR2 removed from
the core. A language without a validated pack simply does not offer the
module.

PACK FORMAT — ``$OKURO_HOME/surveys/instruments/<instrument>.<lang>.json``::

    {
      "instrument": "ncs6",
      "lang": "en",
      "validated": true,
      "source": "Coelho, Hanel & Wolf 2020, Assessment 27(8), appendix",
      "licence": "what the owner holds, from whom",
      "anchors": {"1": "extremely uncharacteristic of me",
                  "5": "extremely characteristic of me"},
      "items": {"01": "...", "02": "...", ...},
      "reverse": ["03", "04"],
      "order": ["01", "02", ...]          # optional administration order
    }

``reverse`` is checked against the keying below. A pack built from the
primary source that disagrees with it is REFUSED, never silently scored —
REI-40's keying here comes from a secondary source and has to earn its
place against the primary one.
"""

from __future__ import annotations

import json
import logging
import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from okuro.db.engine import okuro_home

log = logging.getLogger(__name__)

#: Confidence of an axis scored from a complete validated short form.
#:
#: * Above ``CONF_SINGLE_CARD`` (0.75): k items with published internal
#:   consistency — NCS-6 ω = α = .86-.90 across three samples (N = 1,596);
#:   REI-40 α = .90 rationality, .87 experientiality — against one
#:   paraphrased card with no reliability at all.
#: * Equal to the ceiling of the ``questionnaire`` source tier (T2, 0.9 in
#:   ``peer.sources.SOURCE_TIERS``): a self-report questionnaire is what
#:   this is, and the tier says how far self-report can be trusted.
#: * Below 1.0, which is T3 — a blind check the person could have failed.
#:   A trait score predicts a message preference; it is not that preference
#:   confirmed.
#: * Not above the 0.95 of a preference card: that card asks the preference
#:   the axis encodes in its own words, while a trait score is one inference
#:   away from it. Reliability is not the same thing as relevance.
CONF_VALIDATED = 0.90


@dataclass(frozen=True)
class Instrument:
    """One published short form — structure and scoring, no item wording."""

    instrument_id: str
    title: str
    citation: str
    # Item keys in the published numbering, in published order where known.
    items: tuple[str, ...]
    reverse: frozenset[str]
    points: int
    # Registry axis → the item keys whose mean scores it.
    scales: tuple[tuple[str, tuple[str, ...]], ...]
    keying_source: str
    licence_status: str

    def scale_items(self) -> dict[str, tuple[str, ...]]:
        return dict(self.scales)


_NCS6_ITEMS = ("01", "02", "03", "04", "11", "15")

NCS6 = Instrument(
    instrument_id="ncs6",
    title="Need for Cognition Scale, six-item version (NCS-6)",
    citation=(
        "Lins de Holanda Coelho, G., Hanel, P. H. P., & Wolf, L. J. (2020). "
        "The very efficient assessment of need for cognition: Developing a "
        "six-item version. Assessment, 27(8), 1870-1885. "
        "https://doi.org/10.1177/1073191118793208 (PMC7545655). Items from "
        "Cacioppo, Petty & Kao (1984), J. Personality Assessment 48(3), "
        "306-307; keys are their NCS-18 numbers."
    ),
    items=_NCS6_ITEMS,
    reverse=frozenset({"03", "04"}),
    points=5,
    scales=(("need_for_cognition", _NCS6_ITEMS),),
    # Measured on the article's appendix: items 03 and 04 marked (R); scale
    # 1 = extremely uncharacteristic of me … 5 = extremely characteristic of
    # me. The article states no aggregation rule; the mean is used because
    # it keeps the published 1-5 metric, which is okuro's axis metric.
    keying_source="primary: Coelho et al. 2020, appendix (NCS-6)",
    licence_status=(
        "article CC BY 4.0; items are NCS-18 items held by their authors for "
        "nonprofit educational use only — not bundled (evidence 56760b36)"
    ),
)

_REI_R = tuple(f"R{i:02d}" for i in range(1, 21))
_REI_E = tuple(f"E{i:02d}" for i in range(1, 21))

REI40 = Instrument(
    instrument_id="rei40",
    title="Rational-Experiential Inventory, 40 items (REI-40)",
    citation=(
        "Pacini, R., & Epstein, S. (1999). The relation of rational and "
        "experiential information processing styles to personality, basic "
        "beliefs, and the ratio-bias phenomenon. Journal of Personality and "
        "Social Psychology, 76(6), 972-987. "
        "https://doi.org/10.1037/0022-3514.76.6.972"
    ),
    # Keys number the items WITHIN each scale (R = rationality, E =
    # experientiality), not the original administration order, which was
    # not recovered. A pack carries the published order in "order".
    items=_REI_R + _REI_E,
    # SECONDARY SOURCE (PsyToolkit survey library). Not checked against the
    # JPSP table. Rationality is 5 reversed per 10-item subscale; this list
    # has experientiality at 9 of 20 (4 in Experiential Ability), which may
    # be the published keying or one mis-keyed item. A pack from the primary
    # source that says otherwise is refused, not averaged over.
    reverse=frozenset({
        "R01", "R02", "R04", "R05", "R07", "R08", "R09", "R11", "R12", "R18",
        "E02", "E09", "E10", "E12", "E13", "E14", "E16", "E17", "E20",
    }),
    points=5,
    scales=(("rational", _REI_R), ("experiential", _REI_E)),
    keying_source=(
        "secondary: PsyToolkit survey library (thinking-style-rei); verify "
        "against Pacini & Epstein 1999 before first real use"
    ),
    licence_status=(
        "APA journal article; research use with citation per third parties "
        "only — not bundled (evidence 56760b36)"
    ),
)

#: The REI-10 is the version literally called "short form", but its primary
#: source is an unpublished 1998 inventory whose ten items and keying could
#: not be verified anywhere (evidence 56760b36 §2.2), so it cannot be scored
#: "per the published method". REI-40 is the reference version.
INSTRUMENTS: tuple[Instrument, ...] = (NCS6, REI40)
_BY_ID = {i.instrument_id: i for i in INSTRUMENTS}


def response_id(instrument: Instrument, item: str) -> str:
    """The key an item's answer travels under in ``survey["cognitive"]``."""
    return f"{instrument.instrument_id}_{item}"


# ── licensed packs, from the user's own store ───────────────────────────


@dataclass(frozen=True)
class InstrumentPack:
    instrument: Instrument
    lang: str
    items: dict[str, str]
    anchors: dict[int, str]
    order: tuple[str, ...]
    source: str
    licence: str


def _packs_dir() -> Path:
    home = os.environ.get("OKURO_HOME")
    base = Path(home) if home else okuro_home()
    return base / "surveys" / "instruments"


def _refuse(path: Path, why: str) -> None:
    # A refused pack is a module that silently is not offered, so the reason
    # goes to the log where "why is the validated module missing" is
    # answerable without reading this file.
    log.warning("instrument pack %s refused: %s", path, why)


def _load_pack(instrument: Instrument, lang: str) -> Optional[InstrumentPack]:
    path = _packs_dir() / f"{instrument.instrument_id}.{lang}.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text())
    except Exception as e:  # noqa: BLE001 — unreadable user data must not break the form
        _refuse(path, f"unreadable: {e}")
        return None
    if not isinstance(data, dict):
        _refuse(path, "not a JSON object")
        return None
    if data.get("instrument") != instrument.instrument_id or data.get("lang") != lang:
        _refuse(path, "instrument/lang do not match the file name")
        return None
    if data.get("validated") is not True:
        _refuse(path, "not declared validated — an unvalidated translation of a "
                      "validated instrument is not that instrument")
        return None
    licence = data.get("licence")
    if not isinstance(licence, str) or not licence.strip():
        _refuse(path, "no licence stated — the item texts are not okuro's to ship")
        return None
    items = data.get("items")
    if not isinstance(items, dict) or set(items) != set(instrument.items) or not all(
        isinstance(t, str) and t.strip() for t in items.values()
    ):
        _refuse(path, f"items must be exactly {list(instrument.items)}, each non-empty")
        return None
    reverse = data.get("reverse")
    if not isinstance(reverse, list) or set(reverse) != set(instrument.reverse):
        got = set(reverse) if isinstance(reverse, list) else set()
        _refuse(path, "reverse keying differs from the instrument definition "
                      f"(pack only: {sorted(got - instrument.reverse)}, "
                      f"definition only: {sorted(instrument.reverse - got)}) — "
                      "resolve it against the primary source")
        return None
    raw_anchors = data.get("anchors")
    anchors: dict[int, str] = {}
    if isinstance(raw_anchors, dict):
        for k, v in raw_anchors.items():
            if str(k).isdigit() and 1 <= int(k) <= instrument.points and isinstance(v, str) and v.strip():
                anchors[int(k)] = v.strip()
    if 1 not in anchors or instrument.points not in anchors:
        _refuse(path, f"anchors must label at least 1 and {instrument.points}")
        return None
    order = data.get("order") or list(instrument.items)
    if not isinstance(order, list) or sorted(order) != sorted(instrument.items):
        _refuse(path, "order must be a permutation of the items")
        return None
    return InstrumentPack(
        instrument=instrument,
        lang=lang,
        items={k: v.strip() for k, v in items.items()},
        anchors=anchors,
        order=tuple(order),
        source=str(data.get("source") or ""),
        licence=licence.strip(),
    )


def available_packs(lang: str) -> list[InstrumentPack]:
    """Every instrument with a valid, validated, licensed pack for ``lang``.

    Read on every call, never cached at import: installing or removing a
    pack changes the next form without a restart.
    """
    return [p for i in INSTRUMENTS if (p := _load_pack(i, lang)) is not None]


# ── scoring — structure only, never the pack ────────────────────────────


def _answer(value: Any, points: int) -> Optional[int]:
    """A valid Likert answer, or None. Never clamped: a 7 on a 5-point item
    is a malformed answer, and clamping it to 5 would invent one."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if float(value) != int(value):
        return None
    v = int(value)
    return v if 1 <= v <= points else None


def score_instruments(cognitive: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """``{axis: {value, raw_mean, instrument, items}}`` for every COMPLETE scale.

    The published method, per scale: reverse-keyed items become
    ``points + 1 - x``, then the mean of all the scale's items. A scale with
    any item missing or malformed is not scored at all — a partial short
    form is not the validated instrument, and prorating it would claim a
    reliability nobody measured.

    Scoring reads only the answers and the structure above, never the pack,
    so an answer returned after its pack was removed still scores the same.
    """
    out: dict[str, dict[str, Any]] = {}
    for inst in INSTRUMENTS:
        for axis, keys in inst.scales:
            answers = [_answer(cognitive.get(response_id(inst, k)), inst.points) for k in keys]
            if any(a is None for a in answers):
                continue
            keyed = [
                (inst.points + 1 - a) if k in inst.reverse else a
                for k, a in zip(keys, answers)
            ]
            mean = sum(keyed) / len(keyed)
            out[axis] = {
                # Half-up, not Python's round-half-to-even: a 6-item mean
                # lands on .5 often, and 2.5 -> 2 but 3.5 -> 4 would score
                # the same distance from the middle differently.
                "value": int(math.floor(min(5.0, max(1.0, mean)) + 0.5)),
                "raw_mean": round(mean, 3),
                "instrument": inst.instrument_id,
                "items": len(keys),
            }
    return out


__all__ = [
    "CONF_VALIDATED",
    "INSTRUMENTS",
    "Instrument",
    "InstrumentPack",
    "NCS6",
    "REI40",
    "available_packs",
    "response_id",
    "score_instruments",
]
