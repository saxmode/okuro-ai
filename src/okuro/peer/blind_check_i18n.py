# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: peer.blind_check_i18n — the recipient-facing strings of the offline
#   blind-check file, one catalogue per language, plus the review guard.
# index: BLIND_CATALOGUES | blind_catalogue | require_blind_check_language |
#   blind_check_copy
# AGENT_HEADER_END -->
"""Recipient-facing copy for the offline blind check (A2.1).

SAME PATTERN AS THE SURVEY, NOT A SECOND ONE. ``peer.survey_i18n`` is the
single translation surface for the survey; this module holds only the
strings the blind check adds (the intro, the pair screen) as
:class:`~okuro.peer.survey_i18n.Catalogue` entries keyed like the survey's.
Everything the two files share comes FROM the survey catalogue at render
time, never copied here:

* the privacy notice — the same text and the same ``NOTICE_VERSION``, so a
  consent record means one thing whichever file it came back in, and the
  notice has one legal review, not two;
* the chrome (Next, Back, the download and copy fallback), so a button reads
  the same in both files.

REVIEW STATE. The English strings are the reference. de/fr/it are agent
translations nobody who speaks them has checked, and stay ``reviewed=False``
until someone has. A survey catalogue that passes review does not review
these strings: they are separate words with their own flag.
"""

from __future__ import annotations

from typing import Any

from okuro.peer.survey_i18n import (
    DEFAULT_LANGUAGE,
    NOTICE_VERSION,
    Catalogue,
    catalogue as survey_catalogue,
)

# Chrome the file borrows from the survey catalogue, by key.
SHARED_UI_KEYS: tuple[str, ...] = (
    "next", "back", "finish_download", "download_title", "download_body",
    "copy_hint", "copy_button", "copied",
)

_EN: dict[str, Any] = {
    "ui": {
        "title": "Which version suits you?",
        "eyebrow": "Communication check",
        "intro_heading": "Which version suits you?",
        "intro_hint": "{sender} rewrote {n} short messages, each in two ways. For every pair, pick the version you would rather receive. There are no right or wrong answers, and it takes a few minutes.",
        "pair_of": "Pair {i} of {n}",
        "pair_heading": "Which version would you rather receive?",
        "pair_hint": "Both versions are the same message, written differently. Pick the one that suits you better.",
        "version_a": "Version A",
        "version_b": "Version B",
        "unavailable": "This file has no pairs to show.",
    },
}

_DE: dict[str, Any] = {
    "ui": {
        "title": "Welche Fassung passt zu Ihnen?",
        "eyebrow": "Kommunikations-Check",
        "intro_heading": "Welche Fassung passt zu Ihnen?",
        "intro_hint": "{sender} hat {n} kurze Nachrichten auf je zwei Arten umgeschrieben. Wählen Sie bei jedem Paar die Fassung, die Sie lieber erhalten würden. Es gibt keine richtigen oder falschen Antworten, und es dauert nur wenige Minuten.",
        "pair_of": "Paar {i} von {n}",
        "pair_heading": "Welche Fassung würden Sie lieber erhalten?",
        "pair_hint": "Beide Fassungen sind dieselbe Nachricht, nur anders geschrieben. Wählen Sie die, die Ihnen besser entspricht.",
        "version_a": "Fassung A",
        "version_b": "Fassung B",
        "unavailable": "Diese Datei enthält keine Paare.",
    },
}

_FR: dict[str, Any] = {
    "ui": {
        "title": "Quelle version vous convient ?",
        "eyebrow": "Vérification de communication",
        "intro_heading": "Quelle version vous convient ?",
        "intro_hint": "{sender} a reformulé {n} messages courts, chacun de deux manières. Pour chaque paire, choisissez la version que vous préféreriez recevoir. Il n'y a pas de bonne ou de mauvaise réponse, et cela ne prend que quelques minutes.",
        "pair_of": "Paire {i} sur {n}",
        "pair_heading": "Quelle version préféreriez-vous recevoir ?",
        "pair_hint": "Les deux versions sont le même message, rédigé autrement. Choisissez celle qui vous convient le mieux.",
        "version_a": "Version A",
        "version_b": "Version B",
        "unavailable": "Ce fichier ne contient aucune paire à afficher.",
    },
}

_IT: dict[str, Any] = {
    "ui": {
        "title": "Quale versione fa per lei?",
        "eyebrow": "Verifica della comunicazione",
        "intro_heading": "Quale versione fa per lei?",
        "intro_hint": "{sender} ha riscritto {n} brevi messaggi, ognuno in due modi. Per ogni coppia può scegliere la versione che preferirebbe ricevere. Non ci sono risposte giuste o sbagliate, e bastano pochi minuti.",
        "pair_of": "Coppia {i} di {n}",
        "pair_heading": "Quale versione preferirebbe ricevere?",
        "pair_hint": "Le due versioni sono lo stesso messaggio, scritto in modo diverso: quale le si addice di più?",
        "version_a": "Versione A",
        "version_b": "Versione B",
        "unavailable": "Questo file non contiene coppie da mostrare.",
    },
}

_UNREVIEWED_NOTE = (
    "UNREVIEWED agent translation (2026-10-25) of the blind-check strings "
    "only. The privacy notice and the shared chrome come from "
    "peer.survey_i18n and carry that catalogue's own review state. For the "
    "native reviewer: does 'pair_hint' say the two versions carry the same "
    "content without hinting which one is 'right'? Both versions are shown "
    "under these labels, so a label that reads as a ranking biases the pick."
)

BLIND_CATALOGUES: dict[str, Catalogue] = {
    "en": Catalogue(lang="en", label="English", reviewed=True, strings=_EN,
                    note="Reference catalogue for the blind-check file."),
    "de": Catalogue(lang="de", label="Deutsch", reviewed=False, strings=_DE,
                    note=_UNREVIEWED_NOTE + " Register: 'Sie', de-CH ('ss')."),
    "fr": Catalogue(lang="fr", label="Français", reviewed=False, strings=_FR,
                    note=_UNREVIEWED_NOTE + " Register: 'vous', fr-CH, plain "
                    "spaces before ? as in the survey catalogue."),
    "it": Catalogue(lang="it", label="Italiano", reviewed=False, strings=_IT,
                    note=_UNREVIEWED_NOTE + " Register: 'Lei' without formal "
                    "imperatives, as in the survey catalogue's third pass."),
}


def blind_catalogue(lang: str | None = None) -> Catalogue:
    """The blind-check catalogue for ``lang``, falling back to English."""
    key = (lang or DEFAULT_LANGUAGE).lower().split("-")[0]
    return BLIND_CATALOGUES.get(key) or BLIND_CATALOGUES[DEFAULT_LANGUAGE]


def require_blind_check_language(lang: str | None, *, allow_unreviewed: bool = False) -> str:
    """Resolve ``lang`` and refuse it unless BOTH halves of the file are reviewed.

    The file shows the survey's notice and chrome plus this module's
    strings, so the survey guard runs first (same refusal, same
    ``people.strict`` lenient branch) and then this catalogue's own flag.
    Like the survey guard it fires at CREATION only.
    """
    from okuro.peer.flags import people_strict_enabled, warn_lenient
    from okuro.peer.survey_guard import UnreviewedLanguage, require_deliverable_language

    resolved = require_deliverable_language(
        lang, allow_unreviewed=allow_unreviewed, context="blind_check_html",
    )
    cat = blind_catalogue(resolved)
    if cat.reviewed or allow_unreviewed:
        return cat.lang
    if not people_strict_enabled():
        warn_lenient("blind_check_i18n", f"blind check handed out in unreviewed language {cat.lang!r}")
        return cat.lang
    reviewed = [k for k, c in BLIND_CATALOGUES.items() if c.reviewed]
    raise UnreviewedLanguage(
        f"The {cat.lang!r} blind-check strings have not been reviewed by anyone "
        f"who speaks the language. Reviewed right now: {reviewed}. Either have "
        "them reviewed (reviewed=True on the catalogue in peer/blind_check_i18n.py), "
        "or pass allow_unreviewed=True to send it knowingly."
        + (f" Catalogue note: {cat.note}" if cat.note else "")
    )


def blind_check_copy(lang: str | None = None) -> dict[str, Any]:
    """Everything the file shows in words: ``{lang, translation_reviewed, ui, notice}``.

    ``notice`` is the survey's, with its version — what the consent record
    the file sends back will name.
    """
    blind = blind_catalogue(lang)
    survey = survey_catalogue(blind.lang)
    shared = {k: survey.strings["ui"][k] for k in SHARED_UI_KEYS}
    return {
        "lang": blind.lang,
        "translation_reviewed": bool(blind.reviewed and survey.reviewed),
        "ui": {**shared, **blind.strings["ui"]},
        "notice": {"version": NOTICE_VERSION, **survey.strings["notice"]},
    }


__all__ = [
    "BLIND_CATALOGUES",
    "SHARED_UI_KEYS",
    "blind_catalogue",
    "blind_check_copy",
    "require_blind_check_language",
]
