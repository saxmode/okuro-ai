# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: One language-independent key per survey topic — maps every label a
#   respondent could have tapped (any language, any retired wording) to it.
# index:
#   _RETIRED_LABELS
#   def topic_key
#   def topic_label
#   def normalize_survey_topics
#   def normalize_cognitive_topics
#   def rekey_person_topics
# AGENT_HEADER_END -->
"""Topic keys for the People survey.

A respondent picks knowledge areas from starter chips. Until 2026-09-22 a
pick stored the chip's TRANSLATED label, so the same person re-profiled in
another language, or after a label was reworded, gained a second topic:
"Operations", "Operazioni" and "Gestione operativa" were three topics for one
area. Same class as the seniority defect — a stored value that depended on
the language the form was read in.

Now a pick stores the key ("operations"). This module maps everything that
can still ARRIVE as a label to that key:

  * current labels in every catalogue (derived, never restated here);
  * labels that shipped and were later reworded — files already sent out
    still carry them, and so does stored data (_RETIRED_LABELS).

Anything else is the respondent's own words and stays as typed. Free text
cannot be keyed and is not pretended to be.
"""

from __future__ import annotations

from typing import Any

# Labels that shipped in a catalogue and were later reworded, from the git
# history of peer/survey_i18n.py (every commit since 1a48164c8). Each is
# the chip at the same position as its key, so a respondent who tapped it
# meant that area. Lowercase; matched case-insensitively.
_RETIRED_LABELS: dict[str, str] = {
    # business
    "wirtschaft": "business",
    # sales
    "vertrieb": "sales",
    # finance (earlier passes offered accounting at this position)
    "buchhaltung": "finance",
    "compta": "finance",
    "contabilità": "finance",
    # operations
    "betrieb": "operations",
    "operazioni": "operations",
    # data_analytics
    "daten": "data_analytics",
    "daten & analytik": "data_analytics",
    "données": "data_analytics",
    "données & analyse": "data_analytics",
    "dati": "data_analytics",
    # people_hr
    "personal": "people_hr",
    "personal & hr": "people_hr",
    "personnel": "people_hr",
    "rh & personnel": "people_hr",
    "personale": "people_hr",
    "persone e hr": "people_hr",
    # legal
    "verträge und recht": "legal",
    "contrats et juridique": "legal",
    "contratti e legale": "legal",
}


def _label_index() -> dict[str, str]:
    """lowercase label or key -> key, over every catalogue plus retired labels."""
    from okuro.peer.survey_i18n import CATALOGUES

    index: dict[str, str] = dict(_RETIRED_LABELS)
    for cat in CATALOGUES.values():
        for key, label in cat.strings["knowledge"]["domains"].items():
            index[key.lower()] = key
            index[str(label).strip().lower()] = key
    return index


def topic_keys() -> tuple[str, ...]:
    """The closed key set, in display order (from the English catalogue)."""
    from okuro.peer.survey_i18n import catalogue

    return tuple(catalogue("en").strings["knowledge"]["domains"])


def topic_key(label: Any) -> str | None:
    """The key a label stands for, or None when it is the respondent's own words."""
    if not isinstance(label, str) or not label.strip():
        return None
    return _label_index().get(label.strip().lower())


def topic_label(value: Any, lang: str = "en") -> str:
    """What a reader should SEE for a stored topic: a key's label, else the text.

    Every place that prints a topic goes through this, so storing keys never
    shows "data_analytics" to a person or a prompt.
    """
    from okuro.peer.survey_i18n import catalogue

    text = str(value or "")
    return str(catalogue(lang).strings["knowledge"]["domains"].get(text, text))


def _keyed(value: Any) -> Any:
    key = topic_key(value)
    return key if key else value


def normalize_survey_topics(survey: dict[str, Any]) -> dict[str, Any]:
    """Key the areas and weak spots of an incoming survey, in place and returned.

    Runs on every import path before scoring, so a file generated before
    topics had keys (it sends labels) lands on the same key as a new one.
    """
    know = survey.get("knowledge")
    if not isinstance(know, dict):
        return survey
    for bucket in ("areas", "weaknesses"):
        for item in know.get(bucket) or []:
            if isinstance(item, dict) and "area" in item:
                item["area"] = _keyed(item["area"])
    return survey


def _dedupe(items: list, field: str, score: str) -> list:
    """Collapse entries that now share a key; keep the stronger one, first position."""
    out: list = []
    pos: dict[Any, int] = {}
    for item in items:
        if not isinstance(item, dict) or field not in item:
            out.append(item)
            continue
        k = item[field]
        if k not in pos:
            pos[k] = len(out)
            out.append(item)
            continue
        if not score:
            continue
        kept = out[pos[k]]
        try:
            if float(item.get(score) or 0) > float(kept.get(score) or 0):
                out[pos[k]] = item
        except (TypeError, ValueError):
            pass
    return out


def normalize_cognitive_topics(cognitive: dict[str, Any]) -> dict[str, Any]:
    """Return the topic-bearing fields of a stored ``cognitive`` dict, keyed.

    Only the fields that CHANGED are returned — the caller writes exactly
    those, since apply_profile_delta replaces a field's whole value.
    """
    changed: dict[str, Any] = {}
    specs = (
        ("topic_interests", "topic", "weight"),
        ("knowledge_areas", "area", "depth"),
        ("weaknesses", "area", ""),
    )
    for field, key_field, score in specs:
        items = cognitive.get(field)
        if not isinstance(items, list) or not items:
            continue
        keyed = [
            {**it, key_field: _keyed(it[key_field])}
            if isinstance(it, dict) and key_field in it else it
            for it in items
        ]
        keyed = _dedupe(keyed, key_field, score)
        if keyed != items:
            changed[field] = keyed
    return changed


def rekey_person_topics(person_id: str, *, apply: bool = False) -> dict[str, Any]:
    """Migrate one person's stored topic labels to keys, through the ledger.

    ``apply=False`` reports what WOULD change and writes nothing. With
    ``apply=True`` the change goes through apply_profile_delta, so it leaves
    person_sources rows like every other profile write.
    """
    import json

    from okuro.db import get_db

    row = get_db().fetchone("SELECT cognitive FROM persons WHERE id = ?", (person_id,))
    if not row:
        raise ValueError(f"person not found: {person_id}")
    try:
        cognitive = json.loads(row["cognitive"] or "{}")
    except (TypeError, json.JSONDecodeError):
        cognitive = {}
    if not isinstance(cognitive, dict):
        cognitive = {}

    changed = normalize_cognitive_topics(cognitive)
    report: dict[str, Any] = {
        "person_id": person_id,
        "before": {k: cognitive.get(k) for k in changed},
        "after": changed,
        "applied": False,
    }
    if changed and apply:
        from okuro.peer.sources import apply_profile_delta

        apply_profile_delta(
            person_id,
            source_type="questionnaire",
            source_ref="topic-rekey: stored survey labels -> language-independent keys (A3.3)",
            delta={"communication": {}, "cognitive": changed},
            confidence=0.95,
        )
        report["applied"] = True
    return report


__all__ = [
    "topic_key",
    "topic_keys",
    "topic_label",
    "normalize_survey_topics",
    "normalize_cognitive_topics",
    "rekey_person_topics",
]
