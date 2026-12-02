# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: peer.survey_i18n — every recipient-facing string in the People survey,
#   one catalogue per language. THE single translation surface.
# index: LANGUAGES | Catalogue | CATALOGUES | catalogue | reviewed_languages
# AGENT_HEADER_END -->
"""Recipient-facing survey copy, one catalogue per language.

WHY THIS MODULE EXISTS. Until now the words lived in three places:
``survey.py`` owned the axis statements, ``questionnaire.tsx`` owned the SPA
card copy, and ``offline_survey.py`` owned a third hardcoded copy of the same
cards. That was survivable in one language behind a parity test. In four it
is twelve copies of every sentence, and the parity test can only tell you
they disagree — not which one is right.

So the copy moves HERE and both transports render whatever ``survey_form()``
hands them. Adding a language is a new entry in ``CATALOGUES``; adding a
string is one key, and the key-parity test fails every language that lacks
it.

REVIEW STATUS IS A STATE, NOT A COMMENT. ``reviewed=False`` means the strings
have not been checked by a human who speaks the language. The cards here are
self-report items, NOT validated instrument items: need for cognition,
rational, experiential, numeracy and graph literacy are each ONE paraphrased
card standing in for a construct a multi-item instrument (NCS-6, REI, SNS,
SGL) measures, and are scored at ``CONF_SINGLE_CARD`` 0.75 for that reason
(owner ruling PR2, 2026-09-22). A loose rendering of "I decide by gut /
instinct" still asks something subtly different from the English card, and
the answer is still recorded as if the words were right — 0.95 for a
preference card, 0.75 for a construct card. ``peer.survey_guard`` refuses to
deliver an unreviewed language without an explicit override, so the flag has
teeth rather than good intentions.

The validated instruments themselves are the optional module in
``peer.instruments``. Their item texts never live in this catalogue and are
never LLM-translated: an unvalidated translation of a validated instrument
is not that instrument.

DECISION ON RECORD (the owner, 2026-08-02): translate everything by LLM and
flag it for review, rather than sourcing the published instrument versions
first. The recommendation was the other way round. This docstring is where
that trade-off stays visible.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any
from okuro.db.engine import okuro_home

# Order is display order wherever a language picker is offered.
LANGUAGES: tuple[str, ...] = ("en", "de", "fr", "it")

DEFAULT_LANGUAGE = "en"

# Which wording of the privacy notice a respondent agreed to. A consent
# record carries this, so the day the notice changes it must change too —
# test_notice_text_is_pinned_to_its_version fails until it does. Older
# versions stay in KNOWN_NOTICE_VERSIONS: a file sent out last week was
# answered against last week's notice and is still a valid consent.
NOTICE_VERSION = "2026-09-22"
KNOWN_NOTICE_VERSIONS: tuple[str, ...] = ("2026-09-22",)


@dataclass(frozen=True)
class Catalogue:
    """Every recipient-facing string for one language.

    ``reviewed`` is False until a human who speaks the language has checked
    the ITEMS — not the buttons. Chrome being slightly stiff costs nothing;
    an item that has drifted changes what the axis measures.
    """

    lang: str
    reviewed: bool
    # Endonym — the language's name IN that language. A picker labelled
    # "German" is for people who already read English; "Deutsch" is for the
    # person who needs the German form.
    label: str = ""
    strings: dict[str, Any] = field(default_factory=dict)
    reviewed_by: str | None = None
    reviewed_at: str | None = None
    note: str | None = None
    # Reviews that were done and FAILED. Distinct from reviewed=False, which
    # only says nobody has looked. A catalogue a native speaker has rejected
    # is not the same risk as one nobody has read, and the delivery refusal
    # should not describe them the same way.
    #
    # Each entry: {"date", "reviewer", "verdict"}.
    review_failures: tuple[dict[str, str], ...] = ()


# ── English — the reference catalogue ────────────────────────────────
#
# Every other language is key-checked against this one. Extracted verbatim
# from the copy that shipped in survey.py, questionnaire.tsx and
# offline_survey.py, so switching to catalogue-driven rendering changed no
# recipient-visible word.
_EN: dict[str, Any] = {
    "ui": {
        "eyebrow": "Communication profile",
        "next": "Next",
        "next_area": "Next area",
        "back": "Back",
        "finish": "Finish",
        "finish_download": "Finish & download",
        "saving": "Saving…",
        "add": "Add",
        "keep_going": "Keep going",
        "im_done": "I'm done — finish",
        "step_of": "Step {n} of {total}",
        "not_answered": "— not answered",
        "type_and_enter": "Type and press Enter…",
        "skip_area": "Not sure — skip this area",
        "no_areas": "No areas? That's fine — tap Next.",
        "nothing_here": "Nothing here? Tap Next.",
        "remove": "Remove {name}",
        "your_name": "Your name",
        "of_count": "{i} of {n}",
        "thanks_title": "Thanks — got it.",
        "thanks_body": "Your answers shape how messages are written for you from here on.",
        "already_title": "Already filled in",
        "already_body": "You've answered this before. Nothing more needed.",
        "download_title": "Done — thank you.",
        "download_body": "A file just downloaded. Send {file} back so it can be imported. You can close this page.",
        "copy_hint": "Can't find the file? Copy the text below and paste it into your reply — it works just as well.",
"copy_button": "Copy",
"copied": "Copied — now paste it into your reply.",
        "unavailable": "This form is unavailable — the server sent no steps.",
    },
    # The privacy notice, shown on the first screen before any question.
    # {sender} is the person the survey was sent for — chosen per survey,
    # defaulting to the owner. Changing any of this text is a new notice:
    # bump NOTICE_VERSION (test_notice_text_is_pinned_to_its_version).
    "notice": {
        "title": "Before you start",
        "who_label": "Who is asking",
        "who": "{sender} sent you this survey and is responsible for your answers.",
        "why_label": "Why",
        "why": "So that what {sender} writes for you — messages, documents, presentations — suits the way you like to read.",
        "what_label": "What is kept",
        "what": "Your name, anything optional you add (such as your email or role), your answers, and when you started and finished (to keep the survey short). {sender} may use AI services to adapt texts for you, possibly outside Switzerland.",
        "keep_label": "How long",
        "keep": "Until you ask for it to be deleted. Answers you have not confirmed for 12 months count for less; nothing is deleted automatically.",
        "rights_label": "Your rights",
        "rights": "You can ask {sender} at any time to show you what is kept, to correct it, or to delete all of it. Just reply to the message this survey came with.",
        "voluntary": "Taking part is voluntary. Apart from your name, you can skip any question.",
        "agree": "I agree — start",
        "decline": "No, thanks",
        "declined_title": "Understood — thank you.",
        "declined_body": "No answers were recorded. You can close this page.",
    },
    "steps": {
        "intro": {
            "name": "Welcome",
            "heading": "Communication profile",
            "hint": "A few short questions, about three minutes. Your answers tune how {sender} writes to you: the right level of detail, fewer walls of text. There's more you can add afterwards if you want.",
        },
        "you": {
            "name": "About you",
            "heading": "About you",
            "hint": "A few basics so messages land right.",
            "email_label": "Your email (optional, recommended)",
            "email_hint": "So your answers are linked to you, not to someone with the same name.",
            "profession_label": "Your profession / role",
            "profession_placeholder": "e.g. Product Designer, CFO, Nurse",
            "function_label": "Which area is that closest to?",
            "seniority_label": "Seniority",
        },
        "areas": {
            "name": "Your areas",
            "heading": "What do you work in?",
            "hint": "Tap the areas you know. Add your own.",
        },
        "depth": {
            "name": "Depth",
            "heading": "How deep are you in {area}?",
            "hint": "Pick the closest fit.",
            "recency_label": "Still current?",
        },
        "weak": {
            "name": "Weak spots",
            "heading": "Anything you'd rather have explained — or skipped?",
            "hint": "Optional. Add topics you're not comfortable with.",
            "placeholder": "e.g. Finance, Legal…",
            "explain": "Explain it to me",
            "skip": "Just skip it",
        },
        "nfc": {
            "name": "Reasoning",
            "heading": "When I write to you, how much reasoning do you want?",
            "hint": "Pick the one that fits most of the time.",
        },
        "detail": {
            "name": "Detail",
            "heading": "When I send you something, how much detail do you want?",
            "hint": "Pick the one that fits most of the time.",
        },
        "decide": {
            "name": "Deciding",
            "heading": "When you decide, what do you lean on?",
            "hint": "Two separate things — rate each. Both can be high.",
            "group_rational": "Careful analysis",
            "group_experiential": "Gut / instinct",
        },
        "format": {
            "name": "Format",
            "heading": "To grasp something new, you'd rather…",
            "hint": "Pick what clicks faster for you.",
        },
        "density": {
            "name": "Density",
            "heading": "On a slide or a page, you'd rather…",
            "hint": "How packed should information be?",
        },
        "ambiguity": {
            "name": "Open questions",
            "heading": "When something's uncertain…",
            "hint": "How do you like it handled?",
        },
        "numeracy": {
            "name": "Numbers",
            "heading": "How comfortable are you with numbers?",
            "hint": "So results arrive as figures or as a plain-language gist.",
        },
        "graph_literacy": {
            "name": "Charts",
            "heading": "Charts and graphs…",
            "hint": "Whether a picture of the data helps or gets in the way.",
        },
        "construal": {
            "name": "Altitude",
            "heading": "You care more about…",
            "hint": "Pick the one you reach for first.",
        },
        "framing": {
            "name": "Framing",
            "heading": "Frame things as…",
            "hint": "Which lands better for you?",
        },
        "more": {
            "name": "A bit more?",
            "heading": "That's the essentials — thank you.",
            "hint": "Everything below is optional and makes the fit sharper.",
        },
        "validated_item": {
            "name": "Questionnaire",
            "hint": "How well does this statement describe you?",
        },
        "confidence": {
            "name": "Sure?",
            "heading": "How sure are you about all that?",
            "hint": "Quick gut check on what you just told me.",
            "low": "rough guess",
            "mid": "fairly sure",
            "high": "very sure",
            "untouched": "Drag to answer — or tap Next to skip.",
        },
        "recap": {
            "name": "Recap",
            "heading": "Here's what I got — fix anything.",
            "hint": "Tap Back to change anything. Otherwise, you're done.",
            "you_are": "You're {bits}.",
            "deep_in": "Deep in: {areas}.",
            "want_explained": "Want explained: {areas}.",
            "skip": "Skip: {areas}.",
            "reasoning": "Reasoning",
            "detail": "Detail",
            "decisions": "Decisions: analysis {a}, gut {b}.",
            "format": "Format",
            "density": "Density",
            "uncertainty": "Uncertainty",
            "numbers": "Numbers",
            "charts": "Charts",
            "focus": "Focus",
            "framing": "Framing",
            "confidence": "Confidence",
            "closest_to": "closest to {fn}",
        },
    },
    "modules": {
        "knowledge": {
            "name": "What you know",
            "blurb": "Your areas and how deep you go — sharpens vocabulary per topic.",
        },
        "register": {
            "name": "How you read",
            "blurb": "Density, uncertainty, how you decide.",
        },
        "quant": {
            "name": "Numbers and charts",
            "blurb": "Whether figures and graphs help you or get in the way.",
        },
        "angle": {
            "name": "Your angle",
            "blurb": "Steps vs strategy, risk vs opportunity.",
        },
        "validated": {
            "name": "Research questionnaires",
            "blurb": "Published scientific questionnaires, asked word for word. Longer, and more precise.",
        },
    },
    # Axis items. `statement`/`low`/`high` are the scorer-facing labels;
    # `cards` are what the recipient actually taps. `value` is NEVER
    # translated — it is the datum.
    "axes": {
        "need_for_cognition": {
            "statement": "How much reasoning do you want?",
            "low": "just the conclusion",
            "high": "the full reasoning",
            "cards": [
                [0, "Just the bottom line", "Conclusion first, skip the working"],
                [1.25, "Bottom line + the main reason", "The answer, and the one reason that matters"],
                [3.75, "The key reasons", "The answer and the main steps behind it"],
                [5, "Full reasoning and evidence", "Walk me through every step"],
            ],
        },
        "detail": {
            "statement": "How much detail do you want?",
            "low": "the big picture",
            "high": "every detail",
            "cards": [
                [0, "The big picture", "Just the overview"],
                [1.25, "The main points", "The overview and its key parts"],
                [3.75, "The main points in depth", "Each part with its specifics"],
                [5, "Every detail", "The full breakdown, nothing left out"],
            ],
        },
        "rational": {
            "statement": "I decide by careful analysis.",
            "low": "rarely",
            "high": "always",
            "cards": [
                [0, "Rarely", "I don't analyze much"],
                [1.25, "Sometimes", "For some decisions"],
                [3.75, "Often", "For most decisions"],
                [5, "Almost always", "I think it through"],
            ],
        },
        "experiential": {
            "statement": "I decide by gut / instinct.",
            "low": "rarely",
            "high": "always",
            "cards": [
                [0, "Rarely", "I don't go on gut"],
                [1.25, "Sometimes", "For some decisions"],
                [3.75, "Often", "For most decisions"],
                [5, "Almost always", "I trust my instinct"],
            ],
        },
        "visual_verbal": {
            "statement": "To grasp something new, I'd rather…",
            "low": "read it in words",
            "high": "see it as a diagram",
            "cards": [
                [0, "Read it in words", "Sentences, prose"],
                [5, "See it as a diagram", "Picture, chart, sketch"],
            ],
        },
        "density": {
            "statement": "How should information be packed?",
            "low": "one idea at a time",
            "high": "dense & packed",
            "cards": [
                [0, "One idea at a time", "Lots of space, easy to scan"],
                [1.25, "A few ideas per page", "Light, with room to breathe"],
                [3.75, "Fairly full", "More on the page, still easy to read"],
                [5, "Dense and packed", "Everything on one view"],
            ],
        },
        "ambiguity": {
            "statement": "Open questions and 'it depends'…",
            "low": "I want a clear answer",
            "high": "are fine with me",
            "cards": [
                [0, "Give me one clear answer", "Just tell me what to do"],
                [1.25, "A clear answer, briefly caveated", 'What to do, plus the main "if"'],
                [3.75, "The options, with a lean", "All the options, and which one is recommended"],
                [5, "Show me the options", '"It depends" is fine'],
            ],
        },
        "numeracy": {
            "statement": "How comfortable are you with numbers?",
            "low": "give me the gist",
            "high": "give me the actual figures",
            "cards": [
                [0, "Give me the gist", '"Most of them" beats "63%"'],
                [1.25, "The headline figure", "One number, explained in words"],
                [3.75, "The key figures", "A few numbers, no big table"],
                [5, "Give me the figures", "I want to check the maths"],
            ],
        },
        "graph_literacy": {
            "statement": "Charts and graphs…",
            "low": "I'd rather have it in words",
            "high": "I read them faster than text",
            "cards": [
                [0, "I'd rather have it in words", "Charts slow me down"],
                [1.25, "A very simple chart", "One bar or line, clearly labelled"],
                [3.75, "Most charts are fine", "Two axes and a legend are no problem"],
                [5, "I read charts faster than text", "Show me the shape of it"],
            ],
        },
        "construal": {
            "statement": "I care more about…",
            "low": "the how / the steps",
            "high": "the why / the big picture",
            "cards": [
                [0, "The how — the steps", "Concrete, near-term, actionable"],
                [5, "The why — the big picture", "Strategic, the point of it all"],
            ],
        },
        "regulatory_focus": {
            "statement": "Frame things as…",
            "low": "the risk to manage",
            "high": "the opportunity to chase",
            "cards": [
                [0, "A risk to manage", "What could go wrong, stay safe"],
                [5, "An opportunity to chase", "What we could gain, go for it"],
            ],
        },
    },
    "knowledge": {
        # key -> label. The KEY is what a respondent's pick stores, identical
        # in every language; only the label is translated (same rule as
        # seniority). Retired labels still map to their key through
        # peer.survey_topics, for files sent out before a rename.
        "domains": {
            "business": "Business",
            "strategy": "Strategy",
            "design": "Design",
            "development": "Development",
            "product": "Product",
            "marketing": "Marketing",
            "sales": "Sales",
            "finance": "Finance",
            "operations": "Operations",
            "data_analytics": "Data & analytics",
            "people_hr": "People & HR",
            "legal": "Legal",
            "research": "Research",
            "communications": "Communications",
        },
        "function_other": "Other",
        "seniority": {
            "ic": "IC / hands-on",
            "lead": "Lead / senior",
            "manager": "Manager",
            "director": "Director / VP",
            "executive": "Executive / C-level",
            "founder": "Founder / owner",
        },
        "depth_anchors": [
            "none", "heard of it", "can follow a conversation",
            "can use it with help", "use it independently", "could teach it",
        ],
        "depth_helpers": [
            "Never touched it",
            "Recognize the name",
            "Follow along when others discuss it",
            "Get it done with some support",
            "Handle it on my own",
            "Confident enough to teach it",
        ],
        "detail_prompt": "What do you do with it / like about it?",
        "recency": {
            "current": "Current",
            "rusty": "Rusty",
            "long ago": "Long ago",
        },
    },
}


# ── German ──────────────────────────────────────────────────────────
#
# FORMAL "Sie", Swiss German (de-CH), rewritten 2026-09-21 on the owner's
# ruling of that day. Reverses the informal "du" pass of 2026-08-03.
#
# Formal is not the same as official. What made the 2026-08 formal passes
# read like an authority writing to a citizen was the pile-up of imperatives
# and calques, not "Sie" itself. So: plain everyday verbs, questions where a
# command would sound like a form, and the cards in the respondent's own
# first-person voice, which keeps them out of the Sie/du question entirely.
#
# de-CH: "ss", never the sharp s; «» quotes; Swiss terms where they exist
# (Fliesstext, Pflegefachmann, Geschäftsleitung, Verkauf).
_DE: dict[str, Any] = {
    "ui": {
        "eyebrow": "Kommunikationsprofil",
        "next": "Weiter",
        "next_area": "Nächster Bereich",
        "back": "Zurück",
        "finish": "Abschliessen",
        "finish_download": "Abschliessen und herunterladen",
        "saving": "Wird gespeichert…",
        "add": "Hinzufügen",
        "keep_going": "Weitermachen",
        "im_done": "Ich bin fertig – abschliessen",
        "step_of": "Schritt {n} von {total}",
        "not_answered": "– nicht beantwortet",
        "type_and_enter": "Eintippen und mit Enter bestätigen…",
        "skip_area": "Weiss nicht – Bereich überspringen",
        "no_areas": "Keine Bereiche? Kein Problem – tippen Sie einfach auf Weiter.",
        "nothing_here": "Nichts dabei? Dann einfach weiter.",
        "remove": "{name} entfernen",
        "your_name": "Ihr Name",
        "of_count": "{i} von {n}",
        "thanks_title": "Vielen Dank – Ihre Antworten sind angekommen.",
        "thanks_body": "Ihre Antworten bestimmen ab jetzt, wie Nachrichten für Sie geschrieben werden.",
        "already_title": "Bereits ausgefüllt",
        "already_body": "Sie haben diesen Fragebogen schon beantwortet. Es ist nichts weiter nötig.",
        "download_title": "Fertig – vielen Dank.",
        "download_body": "Soeben wurde eine Datei heruntergeladen. Bitte schicken Sie {file} zurück, damit sie eingelesen werden kann. Sie können diese Seite schliessen.",
        "copy_hint": "Datei nicht gefunden? Kopieren Sie den Text unten und fügen Sie ihn in Ihre Antwort ein – das funktioniert genauso.",
        "copy_button": "Kopieren",
        "copied": "Kopiert – jetzt in Ihre Antwort einfügen.",
        "unavailable": "Dieses Formular ist nicht verfügbar – der Server hat keine Schritte gesendet.",
    },
    "notice": {
        "title": "Bevor Sie beginnen",
        "who_label": "Wer fragt",
        "who": "{sender} hat Ihnen diese Umfrage geschickt und ist für Ihre Antworten verantwortlich.",
        "why_label": "Wozu",
        "why": "Damit das, was {sender} für Sie schreibt – Nachrichten, Dokumente, Präsentationen –, so aufgebaut ist, wie Sie am liebsten lesen.",
        "what_label": "Was gespeichert wird",
        "what": "Ihr Name, freiwillige Angaben wie E-Mail oder Funktion, Ihre Antworten sowie Beginn und Ende des Ausfüllens (damit die Umfrage kurz bleibt). {sender} setzt unter Umständen KI-Dienste ein, um Texte für Sie anzupassen, möglicherweise auch ausserhalb der Schweiz.",
        "keep_label": "Wie lange",
        "keep": "Bis Sie die Löschung verlangen. Antworten, die Sie 12 Monate lang nicht bestätigt haben, fallen weniger ins Gewicht; automatisch gelöscht wird nichts.",
        "rights_label": "Ihre Rechte",
        "rights": "Sie können {sender} jederzeit bitten, Ihnen die gespeicherten Angaben zu zeigen, sie zu berichtigen oder alles zu löschen. Antworten Sie dazu einfach auf die Nachricht, mit der diese Umfrage kam.",
        "voluntary": "Die Teilnahme ist freiwillig. Ausser Ihrem Namen können Sie jede Frage überspringen.",
        "agree": "Einverstanden – starten",
        "decline": "Nein, danke",
        "declined_title": "Verstanden – vielen Dank.",
        "declined_body": "Es wurden keine Antworten gespeichert. Sie können diese Seite schliessen.",
    },
    "steps": {
        "intro": {
            "name": "Willkommen",
            "heading": "Kommunikationsprofil",
            "hint": "Ein paar kurze Fragen, etwa drei Minuten. Ihre Antworten bestimmen, wie {sender} Ihnen schreibt: der passende Detailgrad, weniger Textwüsten. Danach können Sie auf Wunsch noch mehr ergänzen.",
        },
        "you": {
            "name": "Über Sie",
            "heading": "Zu Ihrer Person",
            "hint": "Ein paar Angaben, damit Nachrichten richtig ankommen.",
            "email_label": "Ihre E-Mail-Adresse (freiwillig, empfohlen)",
            "email_hint": "Damit Ihre Antworten Ihnen zugeordnet werden und nicht jemandem mit demselben Namen.",
            "profession_label": "Ihr Beruf / Ihre Funktion",
            "profession_placeholder": "z. B. Produktdesignerin, CFO, Pflegefachmann",
            "function_label": "Welchem Bereich kommt das am nächsten?",
            "seniority_label": "Hierarchiestufe",
        },
        "areas": {
            "name": "Ihre Bereiche",
            "heading": "In welchen Bereichen arbeiten Sie?",
            "hint": "Tippen Sie an, was Sie kennen. Eigene Bereiche können Sie ergänzen.",
        },
        "depth": {
            "name": "Kenntnisstand",
            "heading": "Wie gut kennen Sie sich mit {area} aus?",
            "hint": "Was trifft am ehesten zu?",
            "recency_label": "Noch aktuell?",
        },
        "weak": {
            "name": "Wissenslücken",
            "heading": "Gibt es Themen, die ich Ihnen lieber erklären – oder ganz weglassen soll?",
            "hint": "Optional. Ergänzen Sie Themen, bei denen Sie sich nicht sicher fühlen.",
            "placeholder": "z. B. Finanzen, Recht…",
            "explain": "Bitte erklären",
            "skip": "Einfach weglassen",
        },
        "nfc": {
            "name": "Begründung",
            "heading": "Wenn ich Ihnen schreibe: Wie viel Begründung möchten Sie?",
            "hint": "Was trifft meistens zu?",
        },
        "detail": {
            "name": "Detailgrad",
            "heading": "Wenn ich Ihnen etwas schicke: Wie viel Detail möchten Sie?",
            "hint": "Was trifft meistens zu?",
        },
        "decide": {
            "name": "Entscheiden",
            "heading": "Worauf stützen Sie sich, wenn Sie entscheiden?",
            "hint": "Zwei getrennte Fragen – bitte beide beantworten. Beides kann stark ausgeprägt sein.",
            "group_rational": "Gründliche Analyse",
            "group_experiential": "Bauchgefühl",
        },
        "format": {
            "name": "Darstellung",
            "heading": "Um etwas Neues zu verstehen, möchten Sie es lieber …",
            "hint": "Womit verstehen Sie es schneller?",
        },
        "density": {
            "name": "Dichte",
            "heading": "Auf einer Folie oder Seite hätten Sie lieber …",
            "hint": "Wie dicht darf es sein?",
        },
        "ambiguity": {
            "name": "Offene Fragen",
            "heading": "Wenn etwas unsicher ist …",
            "hint": "Wie soll ich damit umgehen?",
        },
        "numeracy": {
            "name": "Zahlen",
            "heading": "Wie sicher fühlen Sie sich im Umgang mit Zahlen?",
            "hint": "Damit Ergebnisse als Zahlen oder in einfachen Worten kommen.",
        },
        "graph_literacy": {
            "name": "Diagramme",
            "heading": "Diagramme und Grafiken …",
            "hint": "Hilft Ihnen ein Bild der Daten – oder steht es eher im Weg?",
        },
        "construal": {
            "name": "Wie oder warum",
            "heading": "Was ist Ihnen wichtiger?",
            "hint": "Worauf achten Sie zuerst?",
        },
        "framing": {
            "name": "Risiko oder Chance",
            "heading": "Soll ich Ihnen Dinge eher darstellen als …",
            "hint": "Was überzeugt Sie mehr?",
        },
        "more": {
            "name": "Noch mehr?",
            "heading": "Das Wichtigste ist erfasst – vielen Dank.",
            "hint": "Alles Weitere ist freiwillig und macht die Anpassung genauer.",
        },
        "validated_item": {
            "name": "Fragebogen",
            "hint": "Wie gut beschreibt diese Aussage Sie?",
        },
        "confidence": {
            "name": "Sicherheit",
            "heading": "Wie sicher sind Sie sich bei all dem?",
            "hint": "Eine kurze Selbsteinschätzung zu dem, was Sie eben angegeben haben.",
            "low": "grob geschätzt",
            "mid": "ziemlich sicher",
            "high": "sehr sicher",
            "untouched": "Zum Antworten schieben – oder mit Weiter überspringen.",
        },
        "recap": {
            "name": "Zusammenfassung",
            "heading": "Das habe ich verstanden – korrigieren Sie gern.",
            "hint": "Mit Zurück können Sie alles ändern. Sonst sind Sie fertig.",
            "you_are": "Sie sind {bits}.",
            "deep_in": "Gute Kenntnisse in: {areas}.",
            "want_explained": "Bitte erklären: {areas}.",
            "skip": "Weglassen: {areas}.",
            "reasoning": "Begründung",
            "detail": "Detailgrad",
            "decisions": "Entscheidungen: Analyse {a}, Bauchgefühl {b}.",
            "format": "Darstellung",
            "density": "Dichte",
            "uncertainty": "Offene Fragen",
            "numbers": "Zahlen",
            "charts": "Diagramme",
            "focus": "Wie oder warum",
            "framing": "Risiko oder Chance",
            "confidence": "Sicherheit",
            "closest_to": "am ehesten {fn}",
        },
    },
    "modules": {
        "knowledge": {
            "name": "Ihr Wissen",
            "blurb": "Ihre Bereiche und wie tief Sie darin stecken – damit pro Thema die passenden Begriffe fallen.",
        },
        "register": {
            "name": "Wie Sie lesen",
            "blurb": "Dichte, Umgang mit Unsicherheit, wie Sie entscheiden.",
        },
        "quant": {
            "name": "Zahlen und Diagramme",
            "blurb": "Ob Zahlen und Grafiken Ihnen helfen oder im Weg stehen.",
        },
        "angle": {
            "name": "Ihr Blickwinkel",
            "blurb": "Schritte oder Strategie, Risiko oder Chance.",
        },
        "validated": {
            "name": "Wissenschaftliche Fragebögen",
            "blurb": "Veröffentlichte Forschungsfragebögen, Wort für Wort. Dauert länger, misst genauer.",
        },
    },
    "axes": {
        "need_for_cognition": {
            "statement": "Wie viel Begründung möchten Sie?",
            "low": "nur das Fazit",
            "high": "die ganze Begründung",
            "cards": [
                [0, "Nur das Fazit", "Zuerst das Ergebnis, den Weg dorthin brauche ich nicht"],
                [1.25, "Fazit und der wichtigste Grund", "Die Antwort und der eine Grund, auf den es ankommt"],
                [3.75, "Die wichtigsten Gründe", "Die Antwort und die Hauptschritte dahinter"],
                [5, "Die ganze Begründung mit Belegen", "Ich will jeden Schritt nachvollziehen"],
            ],
        },
        "detail": {
            "statement": "Wie viel Detail möchten Sie?",
            "low": "das grosse Ganze",
            "high": "jedes Detail",
            "cards": [
                [0, "Das grosse Ganze", "Nur der Überblick"],
                [1.25, "Die Hauptpunkte", "Der Überblick und seine wichtigsten Teile"],
                [3.75, "Die Hauptpunkte im Detail", "Jeder Teil mit seinen Einzelheiten"],
                [5, "Jedes Detail", "Alles aufgeschlüsselt, nichts weggelassen"],
            ],
        },
        "rational": {
            "statement": "Ich entscheide nach gründlicher Analyse.",
            "low": "selten",
            "high": "immer",
            "cards": [
                [0, "Selten", "Lange analysieren ist nicht meine Art"],
                [1.25, "Manchmal", "Bei einigen Entscheidungen"],
                [3.75, "Oft", "Bei den meisten Entscheidungen"],
                [5, "Fast immer", "Ich denke es gründlich durch"],
            ],
        },
        "experiential": {
            "statement": "Ich entscheide aus dem Bauch heraus.",
            "low": "selten",
            "high": "immer",
            "cards": [
                [0, "Selten", "Aufs Bauchgefühl verlasse ich mich kaum"],
                [1.25, "Manchmal", "Bei einigen Entscheidungen"],
                [3.75, "Oft", "Bei den meisten Entscheidungen"],
                [5, "Fast immer", "Ich vertraue meinem Gespür"],
            ],
        },
        "visual_verbal": {
            "statement": "Um etwas Neues zu verstehen, möchte ich es lieber …",
            "low": "in Worten lesen",
            "high": "als Grafik sehen",
            "cards": [
                [0, "In Worten lesen", "Sätze, Fliesstext"],
                [5, "Als Grafik sehen", "Bild, Diagramm, Skizze"],
            ],
        },
        "density": {
            "statement": "Wie dicht soll Information aufbereitet sein?",
            "low": "ein Gedanke nach dem anderen",
            "high": "dicht und kompakt",
            "cards": [
                [0, "Einen Gedanken nach dem anderen", "Viel Luft, leicht zu überfliegen"],
                [1.25, "Wenige Gedanken pro Seite", "Locker, mit etwas Luft"],
                [3.75, "Ziemlich voll", "Mehr auf der Seite, aber gut lesbar"],
                [5, "Dicht und kompakt", "Alles auf einen Blick"],
            ],
        },
        "ambiguity": {
            "statement": "Offene Fragen und «es kommt darauf an» …",
            "low": "ich will eine klare Antwort",
            "high": "sind für mich in Ordnung",
            "cards": [
                [0, "Eine klare Antwort", "Ich will wissen, was zu tun ist"],
                [1.25, "Eine klare Antwort mit kurzem Vorbehalt", "Was zu tun ist, dazu das wichtigste Wenn"],
                [3.75, "Die Optionen mit einer Empfehlung", "Alle Optionen, und welche empfohlen wird"],
                [5, "Die Optionen", "«Es kommt darauf an» ist für mich in Ordnung"],
            ],
        },
        "numeracy": {
            "statement": "Wie sicher fühlen Sie sich im Umgang mit Zahlen?",
            "low": "das Wesentliche in Worten",
            "high": "die genauen Zahlen",
            "cards": [
                [0, "Das Wesentliche in Worten", "«Die meisten» sagt mir mehr als «63 %»"],
                [1.25, "Die wichtigste Zahl", "Eine Zahl, in Worten erklärt"],
                [3.75, "Die wichtigsten Zahlen", "Einige Zahlen, keine grosse Tabelle"],
                [5, "Die genauen Zahlen", "Ich rechne gern selbst nach"],
            ],
        },
        "graph_literacy": {
            "statement": "Diagramme und Grafiken …",
            "low": "lieber in Worten",
            "high": "lese ich schneller als Text",
            "cards": [
                [0, "Lieber in Worten", "Diagramme bremsen mich"],
                [1.25, "Ein sehr einfaches Diagramm", "Ein Balken oder eine Linie, klar beschriftet"],
                [3.75, "Die meisten Diagramme sind in Ordnung", "Zwei Achsen und eine Legende sind kein Problem"],
                [5, "Diagramme lese ich schneller als Text", "Ich will sehen, wie die Daten verlaufen"],
            ],
        },
        "construal": {
            "statement": "Mir ist wichtiger …",
            "low": "das Wie – die Schritte",
            "high": "das Warum – das grosse Ganze",
            "cards": [
                [0, "Das Wie – die einzelnen Schritte", "Konkret, zeitnah, umsetzbar"],
                [5, "Das Warum – das grosse Ganze", "Strategisch, der Sinn dahinter"],
            ],
        },
        "regulatory_focus": {
            "statement": "Ich möchte Dinge lieber dargestellt haben als …",
            "low": "Risiko, das es zu steuern gilt",
            "high": "Chance, die es zu packen gilt",
            "cards": [
                [0, "Ein Risiko, das es zu steuern gilt", "Was schiefgehen kann – lieber auf Nummer sicher"],
                [5, "Eine Chance, die es zu packen gilt", "Was wir gewinnen können – packen wir es an"],
            ],
        },
    },
    "knowledge": {
        "domains": {
            "business": "Betriebswirtschaft",
            "strategy": "Strategie",
            "design": "Design",
            "development": "Entwicklung",
            "product": "Produkt",
            "marketing": "Marketing",
            "sales": "Verkauf",
            "finance": "Finanzen",
            "operations": "Operations",
            "data_analytics": "Daten und Analyse",
            "people_hr": "Personal und HR",
            "legal": "Recht",
            "research": "Forschung",
            "communications": "Kommunikation",
        },
        "function_other": "Anderes",
        "seniority": {
            "ic": "Fachperson ohne Führung",
            "lead": "Senior / Lead",
            "manager": "Teamleitung",
            "director": "Bereichsleitung",
            "executive": "Geschäftsleitung / C-Level",
            "founder": "Gründer/in, Inhaber/in",
        },
        "depth_anchors": [
            "gar nicht", "schon davon gehört", "kann Gesprächen folgen",
            "kann es mit Unterstützung anwenden", "wende es selbständig an", "könnte es unterrichten",
        ],
        "depth_helpers": [
            "Noch nie damit zu tun gehabt",
            "Kenne den Begriff",
            "Verstehe, worum es geht, wenn andere darüber sprechen",
            "Schaffe es mit etwas Unterstützung",
            "Erledige es allein",
            "Sicher genug, um es anderen beizubringen",
        ],
        "detail_prompt": "Was machen Sie damit / was gefällt Ihnen daran?",
        "recency": {
            "current": "Aktuell",
            "rusty": "Etwas eingerostet",
            "long ago": "Lange her",
        },
    },
}


# ── French ──────────────────────────────────────────────────────────
#
# FORMAL "vous", Swiss French (fr-CH), rewritten 2026-09-21 on the owner's
# ruling of that day. Reverses the informal "tu" pass of 2026-08-03.
# Same approach as German: buttons in the infinitive, the cards in the
# respondent's own voice, epicene wording where it costs nothing, and no
# France-only slang.
_FR: dict[str, Any] = {
    "ui": {
        "eyebrow": "Profil de communication",
        "next": "Suivant",
        "next_area": "Domaine suivant",
        "back": "Retour",
        "finish": "Terminer",
        "finish_download": "Terminer et télécharger",
        "saving": "Enregistrement…",
        "add": "Ajouter",
        "keep_going": "Continuer",
        "im_done": "C'est tout pour moi – terminer",
        "step_of": "Étape {n} sur {total}",
        "not_answered": "– sans réponse",
        "type_and_enter": "Saisissez puis appuyez sur Entrée…",
        "skip_area": "Je ne sais pas – passer ce domaine",
        "no_areas": "Pas de domaine ? Aucun problème – appuyez simplement sur Suivant.",
        "nothing_here": "Rien à ajouter ? Appuyez sur Suivant.",
        "remove": "Retirer {name}",
        "your_name": "Votre nom",
        "of_count": "{i} sur {n}",
        "thanks_title": "Merci, c'est bien reçu.",
        "thanks_body": "Désormais, les messages qui vous sont adressés tiendront compte de vos réponses.",
        "already_title": "Déjà rempli",
        "already_body": "Vous avez déjà répondu. Il n'y a rien d'autre à faire.",
        "download_title": "C'est fait – merci.",
        "download_body": "Un fichier vient d'être téléchargé. Merci de renvoyer {file} pour qu'il puisse être importé. Vous pouvez fermer cette page.",
        "copy_hint": "Vous ne trouvez pas le fichier ? Copiez le texte ci-dessous et collez-le dans votre réponse – cela fonctionne tout aussi bien.",
        "copy_button": "Copier",
        "copied": "Copié – collez-le maintenant dans votre réponse.",
        "unavailable": "Ce formulaire n'est pas disponible – le serveur n'a envoyé aucune étape.",
    },
    "notice": {
        "title": "Avant de commencer",
        "who_label": "Qui pose les questions",
        "who": "{sender} vous a envoyé ce questionnaire et est responsable de vos réponses.",
        "why_label": "Dans quel but",
        "why": "Pour que ce que {sender} rédige pour vous – messages, documents, présentations – corresponde à votre façon de lire.",
        "what_label": "Ce qui est conservé",
        "what": "Votre nom, les informations facultatives que vous ajoutez (p. ex. votre e-mail ou votre fonction), vos réponses, ainsi que l'heure de début et de fin (pour que le questionnaire reste court). {sender} peut recourir à des services d'IA pour adapter les textes, éventuellement hors de Suisse.",
        "keep_label": "Combien de temps",
        "keep": "Jusqu'à ce que vous en demandiez la suppression. Les réponses que vous n'avez pas confirmées depuis 12 mois comptent moins ; rien n'est supprimé automatiquement.",
        "rights_label": "Vos droits",
        "rights": "Vous pouvez demander à tout moment à {sender} de vous montrer ce qui est conservé, de le corriger ou de tout supprimer. Il suffit de répondre au message avec lequel ce questionnaire vous est parvenu.",
        "voluntary": "La participation est facultative. À part votre nom, vous pouvez passer n'importe quelle question.",
        "agree": "J'accepte – commencer",
        "decline": "Non, merci",
        "declined_title": "C'est noté – merci.",
        "declined_body": "Aucune réponse n'a été enregistrée. Vous pouvez fermer cette page.",
    },
    "steps": {
        "intro": {
            "name": "Bienvenue",
            "heading": "Profil de communication",
            "hint": "Quelques questions rapides, environ trois minutes. Vos réponses permettent à {sender} d'adapter sa façon de vous écrire : le bon niveau de détail, moins de pavés de texte. Vous pourrez en ajouter davantage ensuite si vous le souhaitez.",
        },
        "you": {
            "name": "À propos de vous",
            "heading": "À propos de vous",
            "hint": "Quelques repères pour que les messages tombent juste.",
            "email_label": "Votre e-mail (facultatif, recommandé)",
            "email_hint": "Pour que vos réponses vous soient bien attribuées, et non à une personne du même nom.",
            "profession_label": "Votre métier / fonction",
            "profession_placeholder": "p. ex. designer produit, CFO, infirmière",
            "function_label": "De quel domaine est-ce le plus proche ?",
            "seniority_label": "Niveau hiérarchique",
        },
        "areas": {
            "name": "Vos domaines",
            "heading": "Dans quels domaines travaillez-vous ?",
            "hint": "Sélectionnez ceux que vous connaissez, ou ajoutez les vôtres.",
        },
        "depth": {
            "name": "Niveau",
            "heading": "Quel est votre niveau en {area} ?",
            "hint": "Qu'est-ce qui correspond le mieux ?",
            "recency_label": "Toujours d'actualité ?",
        },
        "weak": {
            "name": "Points faibles",
            "heading": "Y a-t-il des sujets que vous préférez que je vous explique – ou que je laisse de côté ?",
            "hint": "Facultatif. Ajoutez les sujets avec lesquels vous êtes moins à l'aise.",
            "placeholder": "p. ex. finances, juridique…",
            "explain": "À m'expliquer",
            "skip": "À laisser de côté",
        },
        "nfc": {
            "name": "Raisonnement",
            "heading": "Quand je vous écris, jusqu'où dois-je détailler mon raisonnement ?",
            "hint": "Choisissez ce qui vaut la plupart du temps.",
        },
        "detail": {
            "name": "Niveau de détail",
            "heading": "Quand je vous envoie quelque chose, quel niveau de détail souhaitez-vous ?",
            "hint": "Choisissez ce qui vaut la plupart du temps.",
        },
        "decide": {
            "name": "Décider",
            "heading": "Quand vous prenez une décision, sur quoi vous appuyez-vous ?",
            "hint": "Deux questions distinctes – répondez aux deux. Les deux peuvent compter beaucoup.",
            "group_rational": "Analyse approfondie",
            "group_experiential": "Intuition",
        },
        "format": {
            "name": "Présentation",
            "heading": "Pour saisir quelque chose de nouveau, vous préférez…",
            "hint": "Qu'est-ce qui vous parle le plus vite ?",
        },
        "density": {
            "name": "Densité",
            "heading": "Sur une diapositive ou une page, vous préférez…",
            "hint": "Quelle densité d'information vous convient ?",
        },
        "ambiguity": {
            "name": "Incertitude",
            "heading": "Quand quelque chose reste incertain…",
            "hint": "Comment préférez-vous que je le traite ?",
        },
        "numeracy": {
            "name": "Chiffres",
            "heading": "Dans quelle mesure êtes-vous à l'aise avec les chiffres ?",
            "hint": "Pour que les résultats arrivent en chiffres ou résumés en mots simples.",
        },
        "graph_literacy": {
            "name": "Graphiques",
            "heading": "Les graphiques et diagrammes…",
            "hint": "Une représentation visuelle des données vous aide-t-elle, ou vous gêne-t-elle ?",
        },
        "construal": {
            "name": "Comment ou pourquoi",
            "heading": "Ce qui compte le plus pour vous…",
            "hint": "Ce vers quoi vous allez en premier.",
        },
        "framing": {
            "name": "Risque ou opportunité",
            "heading": "Dois-je plutôt vous présenter les choses comme…",
            "hint": "Qu'est-ce qui vous convainc le plus ?",
        },
        "more": {
            "name": "Encore un peu ?",
            "heading": "L'essentiel est fait – merci.",
            "hint": "La suite est facultative et permet un ajustement plus fin.",
        },
        "validated_item": {
            "name": "Questionnaire",
            "hint": "Dans quelle mesure cette affirmation vous décrit-elle ?",
        },
        "confidence": {
            "name": "Confiance",
            "heading": "Quelle confiance accordez-vous à ces réponses ?",
            "hint": "Une rapide auto-évaluation de ce que vous venez d'indiquer.",
            "low": "une simple estimation",
            "mid": "plutôt élevée",
            "high": "très élevée",
            "untouched": "Faites glisser pour répondre – ou appuyez sur Suivant pour passer.",
        },
        "recap": {
            "name": "Récapitulatif",
            "heading": "Voici ce que j'ai compris – corrigez si nécessaire.",
            "hint": "Retour pour modifier quoi que ce soit. Sinon, c'est terminé.",
            "you_are": "Vous êtes {bits}.",
            "deep_in": "Bonnes connaissances en : {areas}.",
            "want_explained": "À expliquer : {areas}.",
            "skip": "À laisser de côté : {areas}.",
            "reasoning": "Raisonnement",
            "detail": "Niveau de détail",
            "decisions": "Décisions : analyse {a}, intuition {b}.",
            "format": "Présentation",
            "density": "Densité",
            "uncertainty": "Incertitude",
            "numbers": "Chiffres",
            "charts": "Graphiques",
            "focus": "Comment ou pourquoi",
            "framing": "Risque ou opportunité",
            "confidence": "Confiance",
            "closest_to": "proche de {fn}",
        },
    },
    "modules": {
        "knowledge": {
            "name": "Vos connaissances",
            "blurb": "Vos domaines et votre niveau – pour employer le bon vocabulaire selon le sujet.",
        },
        "register": {
            "name": "Votre façon de lire",
            "blurb": "Densité, incertitude, manière de décider.",
        },
        "quant": {
            "name": "Chiffres et graphiques",
            "blurb": "Si les chiffres et les graphiques vous aident ou vous gênent.",
        },
        "angle": {
            "name": "Votre angle",
            "blurb": "Étapes ou stratégie, risque ou opportunité.",
        },
        "validated": {
            "name": "Questionnaires scientifiques",
            "blurb": "Des questionnaires de recherche publiés, repris mot pour mot. Plus long, mais plus précis.",
        },
    },
    "axes": {
        "need_for_cognition": {
            "statement": "Jusqu'où détailler le raisonnement ?",
            "low": "juste la conclusion",
            "high": "tout le raisonnement",
            "cards": [
                [0, "Juste la conclusion", "La conclusion d'abord, sans le cheminement"],
                [1.25, "La conclusion et la raison principale", "La réponse, et la raison qui compte"],
                [3.75, "Les raisons clés", "La réponse et les principales étapes qui y mènent"],
                [5, "Tout le raisonnement, preuves à l'appui", "Je veux suivre chaque étape"],
            ],
        },
        "detail": {
            "statement": "Quel niveau de détail vous convient ?",
            "low": "la vue d'ensemble",
            "high": "chaque détail",
            "cards": [
                [0, "La vue d'ensemble", "Seulement un survol"],
                [1.25, "Les points principaux", "La vue d'ensemble et ses éléments clés"],
                [3.75, "Les points principaux en détail", "Chaque élément avec ses précisions"],
                [5, "Chaque détail", "Tout, point par point, sans rien omettre"],
            ],
        },
        "rational": {
            "statement": "Je décide après une analyse approfondie.",
            "low": "rarement",
            "high": "toujours",
            "cards": [
                [0, "Rarement", "J'analyse peu"],
                [1.25, "Parfois", "Pour certaines décisions"],
                [3.75, "Souvent", "Pour la plupart des décisions"],
                [5, "Presque toujours", "Je réfléchis à fond"],
            ],
        },
        "experiential": {
            "statement": "Je décide à l'intuition.",
            "low": "rarement",
            "high": "toujours",
            "cards": [
                [0, "Rarement", "Je ne me fie guère à mon intuition"],
                [1.25, "Parfois", "Pour certaines décisions"],
                [3.75, "Souvent", "Pour la plupart des décisions"],
                [5, "Presque toujours", "Je fais confiance à mon instinct"],
            ],
        },
        "visual_verbal": {
            "statement": "Pour saisir quelque chose de nouveau, je préfère…",
            "low": "le lire",
            "high": "le voir sous forme de schéma",
            "cards": [
                [0, "Le lire", "Des phrases, du texte suivi"],
                [5, "Le voir sous forme de schéma", "Image, graphique, croquis"],
            ],
        },
        "density": {
            "statement": "Quelle densité d'information vous convient ?",
            "low": "une idée à la fois",
            "high": "dense et compact",
            "cards": [
                [0, "Une idée à la fois", "Beaucoup d'espace, facile à parcourir"],
                [1.25, "Quelques idées par page", "Léger, avec de l'espace"],
                [3.75, "Assez rempli", "Plus de contenu, mais facile à lire"],
                [5, "Dense et compact", "Tout en un coup d'œil"],
            ],
        },
        "ambiguity": {
            "statement": "Les questions ouvertes et les « ça dépend »…",
            "low": "je veux une réponse claire",
            "high": "me conviennent",
            "cards": [
                [0, "Une réponse claire", "Je veux savoir quoi faire"],
                [1.25, "Une réponse claire, avec une brève réserve", "Quoi faire, et le principal « si »"],
                [3.75, "Les options, avec une préférence", "Les options, et celle qui est recommandée"],
                [5, "Les différentes options", "« Ça dépend » me convient"],
            ],
        },
        "numeracy": {
            "statement": "Dans quelle mesure êtes-vous à l'aise avec les chiffres ?",
            "low": "l'essentiel en mots",
            "high": "les chiffres exacts",
            "cards": [
                [0, "L'essentiel en mots", "« La plupart » me parle plus que « 63 % »"],
                [1.25, "Le chiffre clé", "Un seul chiffre, expliqué en mots"],
                [3.75, "Les chiffres principaux", "Quelques chiffres, sans grand tableau"],
                [5, "Les chiffres exacts", "Je veux pouvoir vérifier les calculs"],
            ],
        },
        "graph_literacy": {
            "statement": "Les graphiques et diagrammes…",
            "low": "je préfère en mots",
            "high": "je les lis plus vite qu'un texte",
            "cards": [
                [0, "Plutôt en mots", "Les graphiques me ralentissent"],
                [1.25, "Un graphique très simple", "Une barre ou une courbe, bien légendée"],
                [3.75, "La plupart des graphiques me conviennent", "Deux axes et une légende ne me gênent pas"],
                [5, "Je lis les graphiques plus vite qu'un texte", "Je veux voir comment les données évoluent"],
            ],
        },
        "construal": {
            "statement": "Ce qui compte le plus pour moi…",
            "low": "le comment – les étapes",
            "high": "le pourquoi – la vue d'ensemble",
            "cards": [
                [0, "Le comment – les étapes", "Concret, à court terme, applicable"],
                [5, "Le pourquoi – la vue d'ensemble", "Stratégique, le sens de tout cela"],
            ],
        },
        "regulatory_focus": {
            "statement": "Je préfère qu'on me présente les choses comme…",
            "low": "un risque à maîtriser",
            "high": "une opportunité à saisir",
            "cards": [
                [0, "Un risque à maîtriser", "Ce qui pourrait mal tourner, rester prudent"],
                [5, "Une opportunité à saisir", "Ce qu'on pourrait gagner, on y va"],
            ],
        },
    },
    "knowledge": {
        "domains": {
            "business": "Gestion d'entreprise",
            "strategy": "Stratégie",
            "design": "Design",
            "development": "Développement",
            "product": "Produit",
            "marketing": "Marketing",
            "sales": "Vente",
            "finance": "Finances",
            "operations": "Opérations",
            "data_analytics": "Données et analyse",
            "people_hr": "Ressources humaines",
            "legal": "Juridique",
            "research": "Recherche",
            "communications": "Communication",
        },
        "function_other": "Autre",
        "seniority": {
            "ic": "Spécialiste (sans encadrement)",
            "lead": "Profil senior / lead",
            "manager": "Responsable d'équipe",
            "director": "Direction / vice-présidence",
            "executive": "Direction générale / C-level",
            "founder": "Fondateur / propriétaire",
        },
        "depth_anchors": [
            "aucun", "j'en ai entendu parler", "je peux suivre une conversation",
            "je peux l'utiliser avec de l'aide", "je l'utilise de façon autonome", "je pourrais l'enseigner",
        ],
        "depth_helpers": [
            "Jamais pratiqué",
            "Je connais le nom",
            "Je comprends quand d'autres en parlent",
            "J'y arrive avec un peu d'aide",
            "Je m'en occupe sans aide",
            "Assez à l'aise pour l'enseigner",
        ],
        "detail_prompt": "Qu'en faites-vous / qu'est-ce qui vous plaît dans ce domaine ?",
        "recency": {
            "current": "D'actualité",
            "rusty": "À rafraîchir",
            "long ago": "Il y a longtemps",
        },
    },
}


# ── Italian ─────────────────────────────────────────────────────────
#
# FORMAL "Lei", Swiss Italian (it-CH), rewritten 2026-09-21 on the owner's
# ruling of that day. The third pass; the two 2026-08 passes failed native
# review. What each got wrong, so the next one does not repeat it:
#
#   * Pass 1 (Lei): the register of an official form — formal imperatives
#     ("Scelga", "Prema", "Mi accompagni") and calques ("Quota" for
#     Altitude, "Inquadramento" for Framing).
#   * Pass 2 (tu): fixed both at sentence level and still failed. It swung
#     into forced colloquialism ("Niente robe", "te la giri", "reggi
#     volentieri", "Dimmi com'è finita") — informal is not the same as
#     everyday.
#
# This pass aims for plain professional Italian: Lei, but instructions as
# questions or "può …" rather than formal imperatives, lowercase lei/suo,
# the usual software verbs on buttons, the cards in the respondent's own
# voice. Whether it lands is the native reviewer's call, not this file's.
_IT: dict[str, Any] = {
    "ui": {
        "eyebrow": "Profilo di comunicazione",
        "next": "Avanti",
        "next_area": "Area successiva",
        "back": "Indietro",
        "finish": "Fine",
        "finish_download": "Concludi e scarica",
        "saving": "Salvataggio…",
        "add": "Aggiungi",
        "keep_going": "Continua",
        "im_done": "Mi fermo qui – concludi",
        "step_of": "Passo {n} di {total}",
        "not_answered": "– nessuna risposta",
        "type_and_enter": "Scrivere e premere Invio…",
        "skip_area": "Non saprei – passo alla prossima",
        "no_areas": "Nessuna area? Nessun problema – può andare avanti.",
        "nothing_here": "Niente da aggiungere? Può andare avanti.",
        "remove": "Rimuovi {name}",
        "your_name": "Nome",
        "of_count": "{i} di {n}",
        "thanks_title": "Grazie, ricevuto.",
        "thanks_body": "D'ora in poi i messaggi per lei terranno conto delle sue risposte.",
        "already_title": "Questionario già compilato",
        "already_body": "Ha già risposto. Non serve altro.",
        "download_title": "Fatto – grazie.",
        "download_body": "È appena stato scaricato un file. Basta rimandare {file} per importare le risposte. Può chiudere questa pagina.",
        "copy_hint": "Non trova il file? Può anche copiare il testo qui sotto e incollarlo nella risposta: funziona allo stesso modo.",
        "copy_button": "Copia",
        "copied": "Copiato – ora può incollarlo nella risposta.",
        "unavailable": "Questo formulario non è disponibile: il server non ha inviato nessun passo.",
    },
    "notice": {
        "title": "Prima di iniziare",
        "who_label": "Chi lo chiede",
        "who": "{sender} le ha inviato questo questionario ed è responsabile delle sue risposte.",
        "why_label": "A cosa serve",
        "why": "A fare in modo che ciò che {sender} scrive per lei – messaggi, documenti, presentazioni – sia adatto al suo modo di leggere.",
        "what_label": "Cosa viene conservato",
        "what": "Il suo nome, le informazioni facoltative che aggiunge (per esempio e-mail o ruolo), le sue risposte e l'ora di inizio e di fine (per mantenere breve il questionario). Per adattare i testi, {sender} può usare servizi di intelligenza artificiale, anche al di fuori della Svizzera.",
        "keep_label": "Per quanto tempo",
        "keep": "Finché non ne chiede la cancellazione. Le risposte che non conferma per 12 mesi contano meno; nulla viene cancellato automaticamente.",
        "rights_label": "I suoi diritti",
        "rights": "Può chiedere in qualsiasi momento a {sender} di mostrarle i dati conservati, di correggerli o di cancellarli tutti. Basta rispondere al messaggio con cui ha ricevuto questo questionario.",
        "voluntary": "La partecipazione è facoltativa. A parte il nome, può saltare qualsiasi domanda.",
        "agree": "Accetto – iniziamo",
        "decline": "No, grazie",
        "declined_title": "D'accordo – grazie.",
        "declined_body": "Nessuna risposta è stata registrata. Può chiudere questa pagina.",
    },
    "steps": {
        "intro": {
            "name": "Inizio",
            "heading": "Profilo di comunicazione",
            "hint": "Qualche domanda veloce, circa tre minuti. Le sue risposte aiutano {sender} a scriverle nel modo giusto: il livello di dettaglio adatto, niente testi chilometrici. Se vuole, dopo può aggiungere altro.",
        },
        "you": {
            "name": "Su di lei",
            "heading": "Qualcosa su di lei",
            "hint": "Qualche informazione di base, perché i messaggi arrivino nel modo giusto.",
            "email_label": "La sua e-mail (facoltativa, consigliata)",
            "email_hint": "Così le sue risposte vengono associate a lei e non a qualcuno con lo stesso nome.",
            "profession_label": "Professione / ruolo",
            "profession_placeholder": "es. product designer, CFO, infermiera",
            "function_label": "A quale ambito si avvicina di più?",
            "seniority_label": "Livello gerarchico",
        },
        "areas": {
            "name": "Ambiti",
            "heading": "In quali ambiti lavora?",
            "hint": "Può sceglierne più di uno e aggiungerne altri.",
        },
        "depth": {
            "name": "Livello",
            "heading": "Qual è il suo livello in {area}?",
            "hint": "Cosa si avvicina di più?",
            "recency_label": "Ancora attuale?",
        },
        "weak": {
            "name": "Punti deboli",
            "heading": "Ci sono argomenti che vuole farsi spiegare, o che preferisce saltare?",
            "hint": "Facoltativo. Può indicare gli argomenti in cui non si sente a suo agio.",
            "placeholder": "es. finanza, diritto…",
            "explain": "Da spiegare",
            "skip": "Da saltare",
        },
        "nfc": {
            "name": "Ragionamento",
            "heading": "Quando le scrivo, quanto devo spiegare il ragionamento?",
            "hint": "Pensando alla maggior parte dei casi.",
        },
        "detail": {
            "name": "Dettaglio",
            "heading": "Quando le mando qualcosa, quanto dettaglio desidera?",
            "hint": "Pensando alla maggior parte dei casi.",
        },
        "decide": {
            "name": "Decisioni",
            "heading": "Quando decide, su cosa si basa?",
            "hint": "Sono due domande distinte, una risposta per ciascuna. Possono valere entrambe.",
            "group_rational": "Analisi accurata",
            "group_experiential": "Istinto",
        },
        "format": {
            "name": "Formato",
            "heading": "Per capire una cosa nuova, preferisce…",
            "hint": "Cosa le risulta più immediato?",
        },
        "density": {
            "name": "Densità",
            "heading": "In una slide o in una pagina, preferisce…",
            "hint": "Quante informazioni per volta?",
        },
        "ambiguity": {
            "name": "Incertezza",
            "heading": "Quando qualcosa è ancora incerto…",
            "hint": "Come preferisce che lo gestisca?",
        },
        "numeracy": {
            "name": "Numeri",
            "heading": "Quanto si trova a suo agio con i numeri?",
            "hint": "Così i risultati arrivano in cifre o spiegati a parole.",
        },
        "graph_literacy": {
            "name": "Grafici",
            "heading": "Grafici e diagrammi…",
            "hint": "Una rappresentazione visiva dei dati la aiuta o la ostacola?",
        },
        "construal": {
            "name": "Come o perché",
            "heading": "Le interessa di più…",
            "hint": "Quello a cui guarda per primo.",
        },
        "framing": {
            "name": "Rischio o opportunità",
            "heading": "Preferisce che le presenti le cose come…",
            "hint": "Cosa la convince di più?",
        },
        "more": {
            "name": "Ancora un po'?",
            "heading": "L'essenziale c'è – grazie.",
            "hint": "Il resto è facoltativo e serve ad adattare meglio i messaggi.",
        },
        "validated_item": {
            "name": "Questionario",
            "hint": "Quanto la descrive questa affermazione?",
        },
        "confidence": {
            "name": "Fiducia",
            "heading": "Quanta fiducia ha in queste risposte?",
            "hint": "Una rapida valutazione di ciò che ha appena indicato.",
            "low": "stima a occhio",
            "mid": "abbastanza alta",
            "high": "molto alta",
            "untouched": "Basta trascinare per rispondere, oppure andare avanti per saltare.",
        },
        "recap": {
            "name": "Riepilogo",
            "heading": "Ecco cosa ho capito: se qualcosa non va, può correggerlo.",
            "hint": "Con Indietro può cambiare qualsiasi risposta. Altrimenti ha finito.",
            "you_are": "Lei è {bits}.",
            "deep_in": "Buona conoscenza di: {areas}.",
            "want_explained": "Da spiegare: {areas}.",
            "skip": "Da saltare: {areas}.",
            "reasoning": "Ragionamento",
            "detail": "Dettaglio",
            "decisions": "Decisioni: analisi {a}, istinto {b}.",
            "format": "Formato",
            "density": "Densità",
            "uncertainty": "Incertezza",
            "numbers": "Numeri",
            "charts": "Grafici",
            "focus": "Come o perché",
            "framing": "Rischio o opportunità",
            "confidence": "Fiducia",
            "closest_to": "ambito {fn}",
        },
    },
    "modules": {
        "knowledge": {
            "name": "Le sue competenze",
            "blurb": "I suoi ambiti e il suo livello – per usare il lessico giusto su ogni tema.",
        },
        "register": {
            "name": "Come legge",
            "blurb": "Densità, incertezza, come decide.",
        },
        "quant": {
            "name": "Numeri e grafici",
            "blurb": "Se cifre e grafici la aiutano o la ostacolano.",
        },
        "angle": {
            "name": "Il suo punto di vista",
            "blurb": "Passaggi o strategia, rischio o opportunità.",
        },
        "validated": {
            "name": "Questionari scientifici",
            "blurb": "Questionari di ricerca pubblicati, ripresi parola per parola. Più lunghi, ma più precisi.",
        },
    },
    "axes": {
        "need_for_cognition": {
            "statement": "Quanto spiegare il ragionamento?",
            "low": "solo la conclusione",
            "high": "tutto il ragionamento",
            "cards": [
                [0, "Solo la conclusione", "Prima la conclusione, senza i passaggi"],
                [1.25, "Conclusione e motivo principale", "La risposta, e il motivo che conta"],
                [3.75, "I motivi principali", "La risposta e i passaggi principali dietro"],
                [5, "Tutto il ragionamento, con le prove", "Voglio seguire ogni passaggio"],
            ],
        },
        "detail": {
            "statement": "Quanto dettaglio desidera?",
            "low": "il quadro generale",
            "high": "ogni dettaglio",
            "cards": [
                [0, "Il quadro generale", "Solo una panoramica"],
                [1.25, "I punti principali", "La panoramica e le sue parti chiave"],
                [3.75, "I punti principali nel dettaglio", "Ogni parte con i suoi dettagli"],
                [5, "Ogni dettaglio", "Tutto, punto per punto, senza tralasciare nulla"],
            ],
        },
        "rational": {
            "statement": "Decido dopo un'analisi accurata.",
            "low": "raramente",
            "high": "sempre",
            "cards": [
                [0, "Raramente", "Analizzo poco"],
                [1.25, "A volte", "Per alcune decisioni"],
                [3.75, "Spesso", "Per la maggior parte delle decisioni"],
                [5, "Quasi sempre", "Ci rifletto a fondo"],
            ],
        },
        "experiential": {
            "statement": "Decido d'istinto.",
            "low": "raramente",
            "high": "sempre",
            "cards": [
                [0, "Raramente", "Non mi affido molto all'istinto"],
                [1.25, "A volte", "Per alcune decisioni"],
                [3.75, "Spesso", "Per la maggior parte delle decisioni"],
                [5, "Quasi sempre", "Mi fido del mio istinto"],
            ],
        },
        "visual_verbal": {
            "statement": "Per capire una cosa nuova, preferisco…",
            "low": "leggerla",
            "high": "vederla in uno schema",
            "cards": [
                [0, "Leggerla", "Frasi, testo scritto"],
                [5, "Vederla in uno schema", "Immagine, grafico, schizzo"],
            ],
        },
        "density": {
            "statement": "Quanto dense devono essere le informazioni?",
            "low": "un concetto alla volta",
            "high": "denso e compatto",
            "cards": [
                [0, "Un concetto alla volta", "Molto spazio, facile da scorrere"],
                [1.25, "Pochi concetti per pagina", "Leggero, con un po' di respiro"],
                [3.75, "Abbastanza pieno", "Più contenuto, ma ancora leggibile"],
                [5, "Denso e compatto", "Tutto in un colpo d'occhio"],
            ],
        },
        "ambiguity": {
            "statement": "Le domande aperte e i «dipende»…",
            "low": "voglio una risposta chiara",
            "high": "per me vanno bene",
            "cards": [
                [0, "Una risposta chiara", "Voglio sapere cosa fare"],
                [1.25, "Una risposta chiara, con una breve riserva", "Cosa fare, e il «se» principale"],
                [3.75, "Le opzioni, con un consiglio", "Le opzioni, e quale è consigliata"],
                [5, "Le varie opzioni", "«Dipende» per me va bene"],
            ],
        },
        "numeracy": {
            "statement": "Quanto si trova a suo agio con i numeri?",
            "low": "il senso, a parole",
            "high": "le cifre precise",
            "cards": [
                [0, "Il senso, a parole", "«La maggior parte» mi dice più di «63 %»"],
                [1.25, "La cifra principale", "Un solo numero, spiegato a parole"],
                [3.75, "Le cifre principali", "Qualche numero, niente tabelle grandi"],
                [5, "Le cifre precise", "Voglio poter verificare i calcoli"],
            ],
        },
        "graph_literacy": {
            "statement": "Grafici e diagrammi…",
            "low": "preferisco a parole",
            "high": "li leggo più in fretta del testo",
            "cards": [
                [0, "Preferisco a parole", "I grafici mi rallentano"],
                [1.25, "Un grafico molto semplice", "Una barra o una linea, ben etichettata"],
                [3.75, "La maggior parte dei grafici va bene", "Due assi e una legenda non sono un problema"],
                [5, "Leggo i grafici più in fretta del testo", "Voglio vedere l'andamento dei dati"],
            ],
        },
        "construal": {
            "statement": "Mi interessa di più…",
            "low": "il come – i passaggi",
            "high": "il perché – il quadro generale",
            "cards": [
                [0, "Il come – i passaggi", "Concreto, a breve termine, attuabile"],
                [5, "Il perché – il quadro generale", "Strategico, il senso di tutto"],
            ],
        },
        "regulatory_focus": {
            "statement": "Preferisco che le cose mi vengano presentate come…",
            "low": "un rischio da gestire",
            "high": "un'opportunità da cogliere",
            "cards": [
                [0, "Un rischio da gestire", "Cosa può andare storto, meglio andarci cauti"],
                [5, "Un'opportunità da cogliere", "Cosa possiamo guadagnare, proviamoci"],
            ],
        },
    },
    "knowledge": {
        "domains": {
            "business": "Economia aziendale",
            "strategy": "Strategia",
            "design": "Design",
            "development": "Sviluppo",
            "product": "Prodotto",
            "marketing": "Marketing",
            "sales": "Vendite",
            "finance": "Finanza",
            "operations": "Gestione operativa",
            "data_analytics": "Dati e analisi",
            "people_hr": "Risorse umane",
            "legal": "Legale",
            "research": "Ricerca",
            "communications": "Comunicazione",
        },
        "function_other": "Altro",
        "seniority": {
            "ic": "Ruolo operativo / specialista",
            "lead": "Senior / referente",
            "manager": "Responsabile di team",
            "director": "Direzione di area / VP",
            "executive": "Direzione generale / C-level",
            "founder": "Fondatore/trice o titolare",
        },
        "depth_anchors": [
            "nessuno", "ne ho sentito parlare", "riesco a seguire una conversazione",
            "ci lavoro con un aiuto", "ci lavoro in autonomia", "potrei insegnarlo",
        ],
        "depth_helpers": [
            "Mai avuto a che fare",
            "Conosco il nome",
            "Capisco quando altri ne parlano",
            "Ci riesco con un po' di supporto",
            "Me ne occupo senza aiuto",
            "Lo saprei spiegare ad altri",
        ],
        "detail_prompt": "Cosa ci fa, o cosa le piace di questo ambito?",
        "recency": {
            "current": "Attuale",
            "rusty": "Da rinfrescare",
            "long ago": "Molto tempo fa",
        },
    },
}


CATALOGUES: dict[str, Catalogue] = {
    "en": Catalogue(
        lang="en",
        label="English",
        reviewed=True,
        strings=_EN,
        note="Reference catalogue. Shipped and read by real users since 2026-06.",
    ),
    "de": Catalogue(
        lang="de",
        label="Deutsch",
        reviewed=False,
        strings=_DE,
        note=(
            "UNREVIEWED LLM translation (Opus, 2026-09-21): formal 'Sie', de-CH, "
            "per the owner's ruling of 2026-09-21. Replaces the informal 'du' "
            "pass of 2026-08-03. For the native reviewer:\n"
            "- Register: 'Sie' with everyday verbs; instructions are polite "
            "imperatives ('Tippen Sie ...'), cards are first person. Does it "
            "read courteous or stiff?\n"
            "- Locale de-CH: 'ss' never the sharp s, «» quotes, Swiss terms "
            "(Fliesstext, Pflegefachmann, Geschäftsleitung, Verkauf). "
            "'Operations' is kept as the loanword Swiss firms use; the "
            "alternative is 'Betrieb'.\n"
            "- Construct fixes against the 2026-08-03 text: rational and "
            "experiential cards are frequencies again (Selten / Manchmal / "
            "Fast immer; 'Fast nie' and 'Kommt drauf an' had moved the scale), "
            "and need_for_cognition's top card has its 'Belege' back.\n"
            "- Check first, wording-sensitive: need_for_cognition ('Begründung' "
            "for reasoning), density cards, confidence captions (they feed "
            "the over-claim check).\n"
            "- The construct cards (need_for_cognition, rational, experiential, "
            "numeracy, graph_literacy) are single-card proxies scored at 0.75, "
            "not items of NCS-6, REI, SNS or SGL, so they do not take a "
            "published instrument's wording. The instruments themselves are the "
            "optional validated module, whose item texts come only from a "
            "licensed, validated pack and never from this catalogue.\n"
            "- Open A/B: seniority label 'Hierarchiestufe' vs 'Funktionsstufe'; "
            "step name 'Wie oder warum' vs 'Flughöhe'.\n"
            "- NEW 2026-09-22 (ruling PR3), unreviewed: every 3-card scale is "
            "now 4 cards without a middle, and the core has a new 'detail' "
            "step (Detailgrad). Check that the two inner cards per axis read as "
            "evenly spaced steps, and that 'Detail' reads as how much detail, "
            "not as 'Begründung' (reasoning).\n"
            "- NEW 2026-09-22, the privacy notice (section 'notice'): "
            "'verantwortlich' for the controller, 'Einverstanden – starten' as "
            "the consent button. Does it read as plain information rather "
            "than legalese? A lawyer's check of the English source is still "
            "open."
        ),
    ),
    "fr": Catalogue(
        lang="fr",
        label="Français",
        reviewed=False,
        strings=_FR,
        note=(
            "UNREVIEWED LLM translation (Opus, 2026-09-21): formal 'vous', "
            "fr-CH, per the owner's ruling of 2026-09-21. Replaces the informal "
            "'tu' pass of 2026-08-03. For the native reviewer:\n"
            "- Register: 'vous', buttons in the infinitive ('Commencer', "
            "'Terminer'), cards in first person. Courteous, or administrative?\n"
            "- Locale fr-CH: neutral vocabulary, no France-only slang; "
            "'opportunité' in its business sense; plain spaces before ? : ! "
            "rather than non-breaking ones.\n"
            "- Gender: epicene where it costs nothing ('spécialiste', "
            "'responsable d'équipe', 'à rafraîchir'); masculine generic "
            "remains in 'Fondateur / propriétaire'. Doublets instead?\n"
            "- Construct fixes against the 2026-08-03 text: rational and "
            "experiential cards are frequencies again (Rarement / Parfois / "
            "Presque toujours); need_for_cognition's top card has 'preuves à "
            "l'appui' back.\n"
            "- Wording-sensitive: the confidence step now asks how much "
            "confidence the person places in their answers (captions: une "
            "simple estimation / plutôt élevée / très élevée), to avoid a "
            "gendered 'sûr·e'. Check it still reads as self-confidence.\n"
            "- The construct cards (need_for_cognition, rational, experiential, "
            "numeracy, graph_literacy) are single-card proxies scored at 0.75, "
            "not items of NCS-6, REI, SNS or SGL. The instruments themselves are "
            "the optional validated module, whose item texts come only from a "
            "licensed, validated pack and never from this catalogue.\n"
            "- NEW 2026-09-22 (ruling PR3), unreviewed: every 3-card scale is "
            "now 4 cards without a middle, and the core has a new 'detail' "
            "step (Niveau de détail). Check that the two inner cards per axis "
            "read as evenly spaced steps, and that 'détail' reads as how much "
            "detail, not as 'raisonnement'.\n"
            "- NEW 2026-09-22, the privacy notice (section 'notice'): "
            "'est responsable de vos réponses' rather than the legal "
            "'responsable du traitement'; 'J'accepte – commencer' as the "
            "consent button. Plain enough, or too loose? A lawyer's check of "
            "the English source is still open."
        ),
    ),
    "it": Catalogue(
        lang="it",
        label="Italiano",
        reviewed=False,
        # review_failures are NOT declared here — they name a real reviewer
        # and quote them. Loaded from the user's own store at import; see
        # _load_review_failures below.
        strings=_IT,
        note=(
            "UNREVIEWED LLM translation (Opus, 2026-09-21): formal 'Lei', "
            "it-CH, per the owner's ruling of 2026-09-21. Third pass; the two "
            "2026-08 passes failed native review ('wooden', 'reads as "
            "technically translated'). For the native reviewer:\n"
            "- Register: 'Lei' without the official-form tone of pass 1. "
            "Instructions are questions or 'può ...' instead of formal "
            "imperatives ('Scelga', 'Prema'); lowercase lei/suo; buttons use "
            "the usual software verbs ('Avanti', 'Aggiungi', 'Copia'). Is "
            "this everyday professional Italian?\n"
            "- Plain, not colloquial: pass 2's forced slang ('Niente robe', "
            "'te la giri', 'reggi volentieri') is gone. If it now reads flat, "
            "say where.\n"
            "- Locale it-CH: 'formulario' instead of 'modulo', «» quotes, "
            "'Economia aziendale' for Business. 'Gestione operativa' replaces "
            "'Operazioni'; one respondent already stores 'Operazioni' as a "
            "topic (todo A3.3).\n"
            "- Seniority: the manager label is now 'Responsabile di team', so "
            "it cannot be read as head of a function. Check the whole ladder "
            "reads in order.\n"
            "- Construct fixes: rational and experiential cards are "
            "frequencies again (Raramente / A volte / Quasi sempre); "
            "need_for_cognition's top card has 'con le prove' back; the "
            "confidence step asks about trust in the answers (stima a occhio / "
            "abbastanza alta / molto alta) to avoid a gendered 'sicuro/a'.\n"
            "- The construct cards (need_for_cognition, rational, experiential, "
            "numeracy, graph_literacy) are single-card proxies scored at 0.75, "
            "not items of NCS-6, REI, SNS or SGL. The instruments themselves are "
            "the optional validated module, whose item texts come only from a "
            "licensed, validated pack and never from this catalogue.\n"
            "- NEW 2026-09-22 (ruling PR3), unreviewed: every 3-card scale is "
            "now 4 cards without a middle, and the core has a new 'detail' "
            "step (Dettaglio). Check that the two inner cards per axis read as "
            "evenly spaced steps, and that 'dettaglio' reads as how much "
            "detail, not as 'ragionamento'.\n"
            "- NEW 2026-09-22, the privacy notice (section 'notice'): "
            "'è responsabile delle sue risposte' rather than the legal "
            "'titolare del trattamento'; 'Accetto – iniziamo' as the consent "
            "button. Plain enough, or too loose? A lawyer's check of the "
            "English source is still open."
        ),
    ),
}


# ── Recorded review FAILURES — the user's data, not okuro's ──────────────
#
# A failure record names a human and quotes their verdict, so it is
# personal content and cannot ship in the package. The MECHANISM (the
# field, the guard's distinct refusal wording) is general and stays in
# code; only the instances live outside, in the user's own store.

_REVIEW_FAILURES_RELPATH = "surveys/review-failures.json"
_REVIEW_FAILURE_KEYS = ("date", "reviewer", "verdict")


def _review_failures_path():
    """``~/.okuro/surveys/review-failures.json``, honouring ``$OKURO_HOME``."""
    import os
    from pathlib import Path

    home = os.environ.get("OKURO_HOME")
    base = Path(home) if home else okuro_home()
    return base / _REVIEW_FAILURES_RELPATH


def _load_review_failures() -> dict[str, tuple[dict[str, str], ...]]:
    """Load ``{lang: (failure, ...)}`` from the user's store.

    Absent, unreadable or malformed yields ``{}``: the catalogues then
    carry no failures and the guard degrades to its "nobody has read it"
    refusal, which is weaker wording but never a wrong claim.

    Entries missing any of date/reviewer/verdict are DROPPED rather than
    passed through — survey_guard indexes all three to build its refusal,
    so a half-written record would raise inside an error path.
    """
    import json

    path = _review_failures_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text())
    except Exception:  # noqa: BLE001 — unreadable user data must not break the form
        return {}
    if not isinstance(data, dict):
        return {}

    out: dict[str, tuple[dict[str, str], ...]] = {}
    for lang, entries in data.items():
        if not isinstance(entries, list):
            continue
        good = tuple(
            {k: str(e[k]) for k in _REVIEW_FAILURE_KEYS}
            for e in entries
            if isinstance(e, dict) and all(e.get(k) for k in _REVIEW_FAILURE_KEYS)
        )
        if good:
            out[lang] = good
    return out


def _apply_review_failures() -> None:
    """Merge loaded failures onto the shipped catalogues, in place."""
    for lang, failures in _load_review_failures().items():
        cat = CATALOGUES.get(lang)
        if cat is not None:
            CATALOGUES[lang] = replace(cat, review_failures=failures)


_apply_review_failures()


def catalogue(lang: str | None = None) -> Catalogue:
    """Return a language's catalogue, falling back to English.

    Falls back rather than raising: a recipient opening a link must always
    get a usable form. The fallback is visible in the returned catalogue's
    ``lang``, so a caller that cares can tell it happened.
    """
    key = (lang or DEFAULT_LANGUAGE).lower().split("-")[0]
    return CATALOGUES.get(key) or CATALOGUES[DEFAULT_LANGUAGE]


def language_choices() -> list[dict[str, Any]]:
    """What a language picker needs: code, endonym, and whether it is checked.

    ``reviewed`` travels so the picker can say so BEFORE the download is
    attempted, rather than the user discovering it through a 409.
    """
    return [
        {"code": c.lang, "label": c.label or c.lang, "reviewed": c.reviewed,
         "note": c.note or ""}
        for k in LANGUAGES if (c := CATALOGUES.get(k))
    ]


def notice_digest() -> str:
    """Fingerprint of the notice text in every language.

    Pinned next to NOTICE_VERSION by a test, so the wording cannot change
    while consent records keep claiming the old version.
    """
    import hashlib
    import json

    body = {k: CATALOGUES[k].strings["notice"] for k in sorted(CATALOGUES)}
    raw = json.dumps(body, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def reviewed_languages() -> tuple[str, ...]:
    """Languages a human who speaks them has actually checked."""
    return tuple(k for k, c in CATALOGUES.items() if c.reviewed)


def available_languages() -> tuple[str, ...]:
    return tuple(k for k in LANGUAGES if k in CATALOGUES)


__all__ = [
    "LANGUAGES",
    "DEFAULT_LANGUAGE",
    "NOTICE_VERSION",
    "KNOWN_NOTICE_VERSIONS",
    "notice_digest",
    "Catalogue",
    "CATALOGUES",
    "catalogue",
    "language_choices",
    "reviewed_languages",
    "available_languages",
]
