# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: peer.profile_v2.selfform_i18n — every respondent-facing word of the
#   profile v2 self-service form, one catalogue per language. The samples are
#   the instrument: one shared scenario, minimal pairs per slider.
# index: SELFFORM_NOTICE_VERSION(S) | ACCESS_CONSENT_VERSION(S) | LANGUAGES |
#   LANGUAGE_CHOICES | ADDRESS_WORDS | Catalogue | CATALOGUES |
#   catalogue | notice_digest | access_consent_digest | word_count
# AGENT_HEADER_END -->
"""Copy for the profile v2 self-service form (build contract r2 §2).

THE SAMPLES ARE THE INSTRUMENT. A respondent never sees a pole label alone:
they see two versions of the same small news and pick the one they would
rather receive. Uncontrolled samples would measure topic, length and writing
quality instead of the dimension (critique M2). So every pair here follows
four rules, in every language:

- ONE shared scenario (``scenario``), shown once. Every sample retells it.
- MINIMAL PAIRS: the two samples carry the same facts at about the same
  length. Only the target dimension differs. ``depth`` is the one slider
  where length IS the dimension.
- Overlapping dimensions are held constant: both ``altitude`` samples open
  with the same ask; both ``evidence`` samples carry the data AND the example.
- Equal quality and neutral-positive labels ("Both are good writing").

Plain B1 wording, except where the dimension needs otherwise (the expert
side of ``vocabulary``, the dense side of ``pace``). A translation must keep
each contrast: drift changes what the item measures (peer.survey_guard).

KEYS ARE DATA. Slider keys, practical keys and option values are registry
keys and are never translated; tests assert both directions. Only labels,
samples and sentences differ between languages.

REVIEW STATUS IS A STATE. Every catalogue is ``reviewed=False`` until a
human who speaks the language has read the ITEMS — English included: this
copy is new (critique M9). The note on each catalogue tells the reviewer
what to check first.

Changing ``notice`` or ``access_consent`` in any language is a new consent
text: bump its version and append it to the known tuple
(tests/peer/test_selfform_i18n.py pins both digests).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Mapping

from okuro.peer.profile_v2 import registry as R

# ── versions of the two consent texts ──────────────────────────────────────
# A consent record names the version it agreed to. Older versions stay in the
# tuple: a file sent out last month was answered against last month's text.
# Prefixed so a selfform version can never collide with a v1 survey notice
# version (those are bare dates): require_consent(known=...) keeps them apart.
# 2026-11-04: the "abroad" sentence names the State and the guarantee — a
# DRAFT for the lawyer; real persons got no form (notices.require_sendable).
# 2026-11-29: en + de carry the text of the agentic legal review d5204cc4 §3
# (controller, contact, purpose, recipients, Ireland + USA with the guarantee,
# 12-month retention, rights incl. the FDPIC) plus the owner's sentence on his
# employer's AI tools; approved by the owner (peer.notices.SELFFORM_APPROVAL).
# fr + it have no reviewed text yet: they keep the 2026-11-04 draft, so a
# form in them stays refused for a real person (409 notice_language).
# 2026-11-29b: the GERMAN wording of both texts re-translated for meaning, not
# word by word (owner rule 2026-11-29, okuro memory 301ffd35; translation
# review 574f78a9): every legal element kept (controller, contact, purpose,
# recipients, Ireland + USA with the guarantee, retention, rights, FDPIC). The
# English text is the one approved as selfform-2026-11-29, unchanged.
SELFFORM_NOTICE_VERSION = "selfform-2026-11-29b"
_DRAFT_NOTICE_VERSION = "selfform-2026-11-04-draft"
SELFFORM_NOTICE_VERSIONS: tuple[str, ...] = (
    SELFFORM_NOTICE_VERSION, "selfform-2026-11-29", _DRAFT_NOTICE_VERSION,
    "selfform-2026-11-01")
ACCESS_CONSENT_VERSION = "selfform-access-2026-11-29b"
_DRAFT_ACCESS_VERSION = "selfform-access-2026-11-04-draft"
ACCESS_CONSENT_VERSIONS: tuple[str, ...] = (
    ACCESS_CONSENT_VERSION, "selfform-access-2026-11-29", _DRAFT_ACCESS_VERSION,
    "selfform-access-2026-11-01")

LANGUAGES: tuple[str, ...] = ("en", "de", "fr", "it")
DEFAULT_LANGUAGE = "en"

# The curated language picker (critique m5). Display names come from
# Intl.DisplayNames in the page, in the form's own language; "other" takes a
# tag checked against registry.LANGUAGE_PATTERN. de-CH is its own entry
# because Swiss German writing has no sharp s.
LANGUAGE_CHOICES: tuple[str, ...] = ("de-CH", "de", "fr", "it", "en", "rm", "es", "pt")

# The real words for the formal/informal split, by PRIMARY subtag (critique
# m4). Only these languages get the address-form question. Words of the
# addressed language, so they are the same in every catalogue. Romansh and
# Portuguese are left out on purpose: their splits are regional and nobody
# has checked a rendering yet.
ADDRESS_WORDS: dict[str, dict[str, str]] = {
    "de": {"formal": "Sie", "informal": "du"},
    "fr": {"formal": "vous", "informal": "tu"},
    "it": {"formal": "Lei", "informal": "tu"},
    "es": {"formal": "usted", "informal": "tú"},
    "nl": {"formal": "u", "informal": "jij"},
}

# Placeholders a string may carry. {sender} is filled with the sender's
# display name and {contact} with the contact email given at download (both
# per form, selfform.form()); {providers} and {controller} come from
# peer.notices (one definition, ``filled``); the rest are page chrome counters
# and lists.
PLACEHOLDERS: frozenset[str] = frozenset(
    {"sender", "contact", "providers", "controller", "n", "total", "lang", "max", "name",
     "list", "value", "file"})


@dataclass(frozen=True)
class Catalogue:
    """Every respondent-facing string of the self-service form, one language.

    Field order follows build contract r2 §2. ``label`` is the endonym for a
    language picker ("Deutsch", not "German"). Plain dicts, as in the v1
    survey catalogue: selfform.form() type-checks them as dicts.
    """

    lang: str
    reviewed: bool
    note: str
    ui: dict[str, str]
    notice: str
    notice_version: str
    access_consent: str
    access_consent_version: str
    scenario: str
    practical: dict[str, dict[str, Any]]
    sliders: dict[str, dict[str, Any]]
    recap: dict[str, dict[str, str]]
    address_words: dict[str, dict[str, str]]
    label: str = ""
    reviewed_by: str | None = None
    reviewed_at: str | None = None


# ── builders ────────────────────────────────────────────────────────────────
#
# One row per slider: (name, question, hint, (low_label, low_sample),
# (high_label, high_sample), low_x, high_x, either). ``low_x``/``high_x`` are
# the recap phrases, poured into the language's own sentence pattern with the
# words the respondent tapped ("a bit" / "clearly"), so the summary repeats
# their own terms back to them.


def _sliders(rows: Mapping[str, tuple], charts: Mapping[str, list] | None = None
             ) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for key, (name, question, hint, low, high, *_rest) in rows.items():
        entry: dict[str, Any] = {
            "name": name, "question": question, "hint": hint,
            "low": {"label": low[0], "sample": low[1]},
            "high": {"label": high[0], "sample": high[1]},
        }
        if charts and key in charts:
            entry["high"]["chart"] = [dict(bar) for bar in charts[key]]
        out[key] = entry
    return out


def _recap(rows: Mapping[str, tuple], pattern: str, a_bit: str, clearly: str
           ) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for key, row in rows.items():
        low_x, high_x, either = row[5], row[6], row[7]
        out[key] = {
            "1": pattern.format(x=low_x, w=clearly),
            "2": pattern.format(x=low_x, w=a_bit),
            "3": either,
            "4": pattern.format(x=high_x, w=a_bit),
            "5": pattern.format(x=high_x, w=clearly),
        }
    return out


def _practical(rows: Mapping[str, tuple]) -> dict[str, dict[str, Any]]:
    return {key: {"name": name, "title": title, "hint": hint, "options": dict(options)}
            for key, (name, title, hint, options) in rows.items()}


# ── English — the reference catalogue ───────────────────────────────────────

_EN_UI: dict[str, str] = {
    "doc_title": "Your communication preferences",
    "noscript": "This form needs JavaScript. Please open the file in a browser such as Firefox, Chrome, Edge or Safari.",
    "step_of": "Step {n} of {total}",
    "next": "Next",
    "back": "Back",
    "finish_now": "Finish now",
    "skip": "Not sure — skip",
    "skip_step": "Skip this question",
    "either": "Either is fine",
    "a_bit": "A bit",
    "clearly": "Clearly",
    "how_much": "How much do you prefer it?",
    "both_good": "Both are good writing — there is no better answer.",
    "scenario_title": "The example news",
    "scenario_again": "Show the example news again",
    "need_strength": "Please choose “A bit” or “Clearly”.",
    "time_core": "The main part takes about 5 minutes. You can stop after any question.",
    "intro_kept": "{sender} uses what okuro, the writing tool, can already do; "
                  "the rest is kept for later.",
    "notice_title": "Before you start",
    "agree": "I agree — start",
    "decline": "No, thanks",
    "declined_title": "Understood — thank you.",
    "declined_body": "Nothing was recorded. You can close this page.",
    "identity_title": "Who are you?",
    "identity_hint": "So {sender} knows whose answers these are.",
    "name_label": "Your name",
    "email_label": "Your email (optional)",
    "email_hint": "Only to tell people with the same name apart.",
    "name_required": "Please enter your name.",
    "lang_pick_legend": "Pick your languages",
    "lang_ranked": "Your languages, in order",
    "lang_first_note": "{sender} writes to you in the first one.",
    "lang_comfort_legend": "How easy is {lang} for you?",
    "lang_up": "Move {lang} up",
    "lang_remove": "Remove {lang}",
    "lang_other_label": "Another language (code, for example nl or pt-BR)",
    "lang_add": "Add",
    "lang_other_invalid": "Please enter a language code such as nl or pt-BR.",
    "lang_max": "You can pick up to {max} languages.",
    "lang_need_comfort": "Please say how easy each language is for you.",
    "address_legend": "In {lang}",
    "fmt_preferred": "Yes, please",
    "fmt_fine": "Fine",
    "fmt_never": "Please not",
    "fmt_note_no_calls": "Calls are now set to “Please not”, because you said you "
                      "can't take calls.",
    "fmt_note_audio_version": "Audio is now set to “Fine”, because you asked for an "
                      "audio version.",
    "access_agree": "I agree that {sender} keeps and uses the access needs I tick.",
    "access_legend": "My access needs",
    "access_withdraw": "Remove the access needs I gave before",
    "access_withdraw_hint": "They are deleted. Nothing new is stored.",
    "gate_title": "Want to fine-tune?",
    "gate_body": "7 more short questions, about 3 minutes. Or stop here — what "
                 "you have answered is enough.",
    "gate_yes": "Yes, 7 more",
    "gate_no": "No, go to the summary",
    "recap_title": "Your summary",
    "recap_hint": "Please check it. Use “Change” to correct anything.",
    "recap_change": "Change",
    "recap_change_label": "Change: {name}",
    "recap_back": "Back to the summary",
    "recap_skipped": "{name}: skipped.",
    "recap_empty": "You have not answered any question yet. That is fine too.",
    "recap_languages": "Languages: {list}.",
    "recap_address": "Address: {list}.",
    "recap_length": "Length: {value}.",
    "recap_formats_yes": "Formats you like: {list}.",
    "recap_formats_no": "Formats you would rather not get: {list}.",
    "recap_access": "Access needs: {list}.",
    "recap_access_withdraw": "Your earlier access needs will be deleted.",
    "export_title": "Send your answers",
    "export_hint": "Nothing has left this page yet. Download the file and send "
                   "it to {sender}.",
    "download": "Download your answers",
    "download_done": "Downloaded: {file}. Please send this file to {sender}.",
    "copy_hint": "Can't find the file? Copy the text below and paste it into "
                 "your reply to {sender}. It works just as well.",
    "copy": "Copy the text",
    "copied": "Copied — now paste it into your reply.",
    "copy_failed": "Copying did not work. Select the text and copy it by hand.",
    "payload_label": "Your answers as text",
    "thanks": "Thank you!",
    "leave_warning": "Your answers are not saved yet. Leave anyway?",
    "chart_label": "Bar chart: {list}",
    "step_notice": "Start",
    "step_identity": "About you",
    "step_fine_tune": "Fine-tune",
    "step_recap": "Summary",
    "step_export": "Send",
}

# Review d5204cc4 §3.1, word for word (its bold labels are plain here: the
# page draws paragraphs, not markup), plus the owner's sentence after the
# Purpose line (owner decision 2026-11-29).
_EN_NOTICE = (
    "{sender} would like to send you messages, documents and presentations in the "
    "way that suits you best. This form asks how you prefer to receive them.\n\n"
    "Responsible: {controller}. Contact: {contact}.\n\n"
    "Purpose: your answers are used only to adapt texts that {sender} sends you. "
    "{sender} may also use your answers in the AI tools of his employer to prepare "
    "messages for you.\n\n"
    "What is kept: your answers, when you started and finished, and your name and "
    "email if you enter them. They are stored on {sender}'s computer in "
    "Switzerland.\n\n"
    "AI services: to adapt a text for you, {sender} sends the text, together with "
    "short writing instructions derived from your answers (for example \"short "
    "paragraphs under headings\"), to an AI service: {providers}. Your answers are "
    "not sent word for word, but the text may name you. The providers process the "
    "data in Ireland and in the USA. For Ireland, the Swiss Federal Council has "
    "recognised an adequate level of data protection; for the USA, the providers' "
    "standard contractual clauses apply (for Google also the Swiss-U.S. Data Privacy "
    "Framework). The services are set so that they do not use these texts to train "
    "their models.\n\n"
    "Nothing leaves this page by itself. At the end you get a file and decide "
    "whether to send it to {contact}.\n\n"
    "How long: as long as {sender} sends you such texts, and at most 12 months "
    "after the last one — or until you ask for deletion.\n\n"
    "Your rights: you can ask at any time what is kept, where it came from and to "
    "whom it went, and have it corrected or deleted, or object to its use. Write to "
    "{contact}. You can also contact the Federal Data Protection and Information "
    "Commissioner (FDPIC).\n\n"
    "Taking part is voluntary. You can skip any question."
)

# Review d5204cc4 §3.3: the abroad sentence of the access-needs consent.
_EN_ACCESS = (
    "Access needs can say something about your health, so they have their own "
    "agreement.\n\n"
    "Why: {sender} uses them only to make texts easier for you to use — for "
    "example larger text or an audio version.\n\n"
    "AI: to adapt the texts, your access needs are passed to the AI services named "
    "under «Before you start» ({providers}), only as writing instructions such as "
    "\"larger text\", and processed in Ireland and the USA under the safeguards "
    "named there.\n\n"
    "Optional: you can leave this part empty. Everything else in the form still "
    "works.\n\n"
    "Withdraw at any time: ask {sender}, or tick “Remove the access needs I gave "
    "before” on a new form from {sender}. They are then deleted, also from the "
    "history."
)

_EN_SCENARIO = (
    "All examples tell the same small news: the new booking tool starts on "
    "14 March instead of 28 February. One error is still open. It costs "
    "CHF 4,000 more (about 5%)."
)

_EN_SLIDERS: dict[str, tuple] = {
    "start_with": (
        "What comes first",
        "Which do you want first: the background, or the answer?",
        "Both say the same. Only the order changes.",
        ("Some background first",
         "The tests of the new booking tool found one error that is still open. "
         "So the start moves from 28 February to 14 March, and it costs CHF 4,000 "
         "more (about 5%). Please confirm the new date by Friday."),
        ("The answer first",
         "Please confirm the new date by Friday: the booking tool now starts on "
         "14 March, not 28 February. The tests found one error that is still "
         "open, and it costs CHF 4,000 more (about 5%)."),
        "some background first", "the answer first",
        "Background or answer first: either is fine for you.",
    ),
    "depth": (
        "How much detail",
        "How much detail do you want in the message itself?",
        "Nothing is deleted. What is not in the message goes into a “Details” "
        "part at the end.",
        ("The essentials",
         "The booking tool starts on 14 March instead of 28 February, because one "
         "error is still open. It costs CHF 4,000 more (about 5%).\n"
         "Details (at the end): the test results, the open error, the cost "
         "breakdown."),
        ("All the details",
         "The booking tool starts on 14 March instead of 28 February. The tests "
         "found 3 errors in 200 bookings; 2 are fixed. The open one loses "
         "bookings that go past midnight. The extra CHF 4,000 (about 5%) pays for "
         "two more weeks of the supplier's work."),
        "the essentials", "all the details",
        "Essentials or all the details: either is fine for you.",
    ),
    "shape": (
        "Text or bullet points",
        "Do you want flowing text or bullet points?",
        "Same facts on both sides.",
        ("Flowing text",
         "The new booking tool now starts on 14 March instead of 28 February. One "
         "error is still open, and fixing it takes two more weeks. This costs "
         "CHF 4,000 more, which is about 5% of the budget."),
        ("Bullet points",
         "• New start: 14 March instead of 28 February\n"
         "• Reason: one error is still open; fixing it takes two more weeks\n"
         "• Cost: CHF 4,000 more, about 5% of the budget"),
        "flowing text", "bullet points",
        "Flowing text or bullet points: either is fine for you.",
    ),
    "pace": (
        "Sentence length",
        "Do you want short sentences or fuller ones?",
        "Both have the same facts. Only the sentences change.",
        ("Short sentences, one fact each",
         "The booking tool starts later. The new date is 14 March, not "
         "28 February. One error is still open. The delay costs CHF 4,000 more. "
         "That is about 5%."),
        ("Fuller sentences that link the facts",
         "The booking tool starts on 14 March rather than 28 February, because one "
         "error is still open, and the delay costs CHF 4,000 more, which is about "
         "5%."),
        "short sentences", "fuller sentences",
        "Short or fuller sentences: either is fine for you.",
    ),
    "numbers": (
        "Numbers",
        "How do you like numbers?",
        "Every number is always kept. Only the way it is shown changes.",
        ("Numbers with their plain meaning",
         "In the tests, 3 of 200 bookings had an error — about 1 in 70. 2 are "
         "fixed now. The delay costs CHF 4,000 more, about one twentieth of the "
         "budget (5%)."),
        ("Exact figures",
         "In the tests, 3 of 200 bookings had an error (1.5%). 2 are fixed now. "
         "The delay costs CHF 4,000 more (5.0% of the CHF 80,000 budget)."),
        "numbers with their plain meaning", "exact figures",
        "Plain meaning or exact figures: either is fine for you.",
    ),
    "decisions": (
        "Options and recommendation",
        "When there is a choice to make, what do you want first?",
        "You always get both: the options and a recommendation.",
        ("The options first",
         "There are two options. A: start on 14 March with the error fixed; this "
         "costs CHF 4,000 more. B: start on 28 February and fix the error later; "
         "late-night bookings may be lost until then. We recommend A."),
        ("The recommendation first",
         "We recommend starting on 14 March with the error fixed; this costs "
         "CHF 4,000 more. The other option: start on 28 February and fix the "
         "error later; late-night bookings may be lost until then."),
        "the options first", "the recommendation first",
        "Options or recommendation first: either is fine for you.",
    ),
    "vocabulary": (
        "Words",
        "In your own field: everyday words, or the field's own terms?",
        "Imagine the example comes from your own field. Outside your field, "
        "terms are explained.",
        ("Everyday words",
         "The booking tool starts two weeks later, on 14 March. One error is still "
         "open: bookings that go past midnight get lost."),
        ("Field terms",
         "Go-live slips two weeks to 14 March. One blocker bug is still open: "
         "cross-midnight bookings get dropped."),
        "everyday words in your field", "the field's own terms",
        "Everyday words or field terms: either is fine for you.",
    ),
    "focus": (
        "One topic or the overview",
        "When news touches several things, how should it be organised?",
        "Both mention everything. Only the order and the weight change.",
        ("The main topic first",
         "The booking tool starts on 14 March instead of 28 February, because one "
         "error is still open. It costs CHF 4,000 more.\n"
         "Also affected: the training dates and the help page. Both follow the "
         "new start date."),
        ("An overview first",
         "This news touches three things: the start date, the training dates and "
         "the help page. The start date moves the other two.\n"
         "Start date: 14 March instead of 28 February, because one error is still "
         "open. It costs CHF 4,000 more."),
        "the main topic first", "an overview first",
        "Main topic or overview first: either is fine for you.",
    ),
    "reasoning": (
        "Reasons",
        "Do you want the reason right after each point, or the points alone with "
        "the reasons at the end?",
        "Reasons are never removed. With “Points first” they move to “Details” "
        "at the end.",
        ("Points first, reasons at the end",
         "We move the start to 14 March. We keep the budget.\n"
         "Details: the start moves because one error is still open. The budget "
         "holds because the extra CHF 4,000 fits our reserve."),
        ("Each point with its reason",
         "We move the start to 14 March, because one error is still open. We keep "
         "the budget, because the extra CHF 4,000 fits our reserve."),
        "the points first and the reasons at the end", "each point with its reason",
        "Reasons at the end or with each point: either is fine for you.",
    ),
    "altitude": (
        "Steps or the bigger picture",
        "After the main point, what do you want next: the steps, or why it "
        "matters?",
        "Both messages start the same way. Look at what comes second.",
        ("The steps next",
         "Please test your team's bookings on Monday. 1) Open the tool. 2) Book "
         "one late slot. 3) Post any error in the chat. Why: the 14 March date "
         "depends on one last error, and real bookings find it fastest."),
        ("The bigger picture next",
         "Please test your team's bookings on Monday. The 14 March date depends on "
         "one last error, and real bookings find it fastest. Steps: open the "
         "tool, book one late slot, post any error in the chat."),
        "the steps next", "the bigger picture next",
        "Steps or bigger picture next: either is fine for you.",
    ),
    "evidence": (
        "Numbers or an example",
        "What helps you understand a point faster: the numbers behind it, or a "
        "real example?",
        "You get both. Only what is already in the message is used. Nothing is "
        "made up.",
        ("The numbers first",
         "Tests found 3 errors in 200 bookings (1.5%); 2 are fixed. For example, a "
         "booking from 23:30 to 00:30 disappeared — that is the one still open."),
        ("An example first",
         "In a test, a booking from 23:30 to 00:30 disappeared. That is the one "
         "error still open. Overall, tests found 3 errors in 200 bookings (1.5%); "
         "2 are fixed."),
        "the numbers first", "an example first",
        "Numbers or an example first: either is fine for you.",
    ),
    "certainty": (
        "Where the “ifs” go",
        "Most news has some “ifs”. Where do you want them?",
        "Nothing uncertain is ever left out. This only decides where it goes.",
        ("Next to each point",
         "We start on 14 March, if the last error is fixed by Friday. It costs "
         "about CHF 4,000 more, up to CHF 5,000 if we need extra licences."),
        ("Points first, “ifs” in one note",
         "We start on 14 March. It costs CHF 4,000 more.\n"
         "Note: the date needs the last error fixed by Friday, and extra licences "
         "could raise the cost to CHF 5,000."),
        "the “ifs” next to each point", "the points first and the “ifs” in one note",
        "“Ifs” next to each point or in one note: either is fine for you.",
    ),
    "framing": (
        "Risk or chance first",
        "When news has a risk and a chance in it, which do you want to read first?",
        "You always get both, with the same weight. Only the order changes.",
        ("The risk first",
         "Risk: one error is still open and could delay us again. Chance: the two "
         "extra weeks let us add the calendar export that customers asked for."),
        ("The chance first",
         "Chance: the two extra weeks let us add the calendar export that "
         "customers asked for. Risk: one error is still open and could delay us "
         "again."),
        "the risk first", "the chance first",
        "Risk or chance first: either is fine for you.",
    ),
    "visuals": (
        "Words or a chart",
        "In slides and reports: numbers in words, or a small chart?",
        "A chart never replaces the numbers.",
        ("In words",
         "Tests: 3 errors found, 2 fixed, 1 still open.\n"
         "Takeaway: one error left."),
        ("A small chart",
         "Takeaway: one error left."),
        "numbers in words in slides and reports", "a small chart in slides and reports",
        "Words or a chart: either is fine for you.",
    ),
}
_EN_CHARTS = {"visuals": [{"label": "Found", "value": 3},
                          {"label": "Fixed", "value": 2},
                          {"label": "Open", "value": 1}]}

_EN_PRACTICAL: dict[str, tuple] = {
    "language": (
        "Languages",
        "Which languages do you read?",
        "Pick one or more. Put first the one you want {sender} to write in.",
        {"effortless": "Easy, no effort", "fine": "Fine", "effort": "Takes effort"},
    ),
    "address_form": (
        "Address",
        "How would you like {sender} to address you?",
        "Only for languages that have a formal and an informal form.",
        {"formal": "formal", "informal": "informal"},
    ),
    "length": (
        "Length",
        "How long should a message to you usually be?",
        "Anything longer goes into a “Details” part at the end, so nothing is lost.",
        {"lt1": "Under 1 minute to read", "1to3": "1 to 3 minutes",
         "3to10": "3 to 10 minutes", "gt10": "Longer is fine"},
    ),
    "formats": (
        "Formats",
        "Which formats do you like to get?",
        "For each one: “Yes, please”, “Fine” or “Please not”.",
        {"page": "A short text or email", "long_doc": "A long document",
         "deck": "Slides", "audio": "Audio to listen to", "video": "Video",
         "chat": "A chat message", "call": "A phone or video call"},
    ),
    "access_needs": (
        "Access needs",
        "Access needs",
        "Optional. Only if something makes texts easier for you to use.",
        {"audio_version": "An audio version to listen to",
         "larger_text": "Texts that still work in large print",
         "screen_reader": "Texts that work well with a screen reader",
         "easy_language": "Easy language",
         "captions": "Everything important also in writing, never only in audio "
                     "or video",
         "no_calls": "I can't take calls (for example hearing or speech)"},
    ),
}

# ── Deutsch (de-CH, «Sie») ──────────────────────────────────────────────────

_DE_UI: dict[str, str] = {
    "doc_title": "Ihre Kommunikationswünsche",
    "noscript": "Dieses Formular braucht JavaScript. Bitte öffnen Sie die Datei in einem Browser wie Firefox, Chrome, Edge oder Safari.",
    "step_of": "Schritt {n} von {total}",
    "next": "Weiter",
    "back": "Zurück",
    "finish_now": "Jetzt abschliessen",
    "skip": "Weiss nicht – überspringen",
    "skip_step": "Diese Frage überspringen",
    "either": "Beides passt",
    "a_bit": "Etwas",
    "clearly": "Deutlich",
    "how_much": "Wie stark ziehen Sie diese Version vor?",
    "both_good": "Beide Texte sind gut geschrieben – es gibt kein Richtig oder Falsch.",
    "scenario_title": "Die Beispiel-Nachricht",
    "scenario_again": "Beispiel-Nachricht nochmals zeigen",
    "need_strength": "Bitte wählen Sie «Etwas» oder «Deutlich».",
    "time_core": "Der Hauptteil dauert etwa 5 Minuten. Sie können nach jeder Frage "
                 "aufhören.",
    "intro_kept": "{sender} nutzt von Ihren Angaben, was okuro, das Schreibwerkzeug, "
                  "schon umsetzen kann; der Rest wird für später aufbewahrt.",
    "notice_title": "Bevor Sie beginnen",
    "agree": "Einverstanden – starten",
    "decline": "Nein, danke",
    "declined_title": "Verstanden – vielen Dank.",
    "declined_body": "Es wurde nichts gespeichert. Sie können diese Seite schliessen.",
    "identity_title": "Wer sind Sie?",
    "identity_hint": "Damit {sender} weiss, von wem diese Antworten sind.",
    "name_label": "Ihr Name",
    "email_label": "Ihre E-Mail-Adresse (freiwillig)",
    "email_hint": "Nur, um Personen mit gleichem Namen zu unterscheiden.",
    "name_required": "Bitte geben Sie Ihren Namen ein.",
    "lang_pick_legend": "Ihre Sprachen auswählen",
    "lang_ranked": "Ihre Sprachen, der Reihe nach",
    "lang_first_note": "{sender} schreibt Ihnen in der ersten Sprache.",
    "lang_comfort_legend": "Wie leicht fällt Ihnen {lang}?",
    "lang_up": "{lang} nach oben schieben",
    "lang_remove": "{lang} entfernen",
    "lang_other_label": "Andere Sprache (Code, zum Beispiel nl oder pt-BR)",
    "lang_add": "Hinzufügen",
    "lang_other_invalid": "Bitte geben Sie einen Sprachcode wie nl oder pt-BR ein.",
    "lang_max": "Sie können bis zu {max} Sprachen wählen.",
    "lang_need_comfort": "Bitte geben Sie für jede Sprache an, wie leicht sie Ihnen "
                         "fällt.",
    "address_legend": "Auf {lang}",
    "fmt_preferred": "Ja, gerne",
    "fmt_fine": "Ist in Ordnung",
    "fmt_never": "Lieber nicht",
    "fmt_note_no_calls": "Anrufe stehen jetzt auf «Lieber nicht», weil Sie angegeben "
                      "haben, dass Sie keine Anrufe annehmen können.",
    "fmt_note_audio_version": "Audio steht jetzt auf «Ist in Ordnung», weil Sie eine "
                      "Audio-Version wünschen.",
    "access_agree": "Ich bin einverstanden, dass {sender} die Bedürfnisse zur "
                    "Barrierefreiheit, die ich ankreuze, aufbewahrt und nutzt.",
    "access_legend": "Meine Bedürfnisse zur Barrierefreiheit",
    "access_withdraw": "Meine früher angegebenen Bedürfnisse zur Barrierefreiheit löschen",
    "access_withdraw_hint": "Die früheren Angaben werden gelöscht. Es wird nichts Neues "
                            "gespeichert.",
    "gate_title": "Möchten Sie es genauer einstellen?",
    "gate_body": "Noch 7 kurze Fragen, etwa 3 Minuten. Oder Sie hören hier auf – "
                 "Ihre bisherigen Antworten genügen.",
    "gate_yes": "Ja, 7 weitere",
    "gate_no": "Nein, zur Übersicht",
    "recap_title": "Ihre Übersicht",
    "recap_hint": "Bitte prüfen Sie Ihre Angaben. Mit «Ändern» können Sie jede "
                  "Angabe korrigieren.",
    "recap_change": "Ändern",
    "recap_change_label": "Ändern: {name}",
    "recap_back": "Zurück zur Übersicht",
    "recap_skipped": "{name}: übersprungen.",
    "recap_empty": "Sie haben noch keine Frage beantwortet. Das ist auch in Ordnung.",
    "recap_languages": "Sprachen: {list}.",
    "recap_address": "Anrede: {list}.",
    "recap_length": "Länge: {value}.",
    "recap_formats_yes": "Formate, die Sie gerne erhalten: {list}.",
    "recap_formats_no": "Formate, die Sie lieber nicht erhalten: {list}.",
    "recap_access": "Barrierefreiheit: {list}.",
    "recap_access_withdraw": "Ihre früheren Bedürfnisse zur Barrierefreiheit werden "
                             "gelöscht.",
    "export_title": "Antworten senden",
    "export_hint": "Bisher hat nichts diese Seite verlassen. Laden Sie die Datei "
                   "herunter und senden Sie sie an {sender}.",
    "download": "Antworten herunterladen",
    "download_done": "Heruntergeladen: {file}. Bitte senden Sie diese Datei an {sender}.",
    "copy_hint": "Sie finden die Datei nicht? Kopieren Sie den Text unten und fügen "
                 "Sie ihn in Ihre Antwort an {sender} ein. Das funktioniert genauso gut.",
    "copy": "Text kopieren",
    "copied": "Kopiert – fügen Sie ihn jetzt in Ihre Antwort ein.",
    "copy_failed": "Das Kopieren hat nicht funktioniert. Markieren Sie den Text und "
                   "kopieren Sie ihn von Hand.",
    "payload_label": "Ihre Antworten als Text",
    "thanks": "Vielen Dank!",
    "leave_warning": "Ihre Antworten sind noch nicht gespeichert. Seite trotzdem verlassen?",
    "chart_label": "Balkendiagramm: {list}",
    "step_notice": "Start",
    "step_identity": "Zu Ihnen",
    "step_fine_tune": "Feineinstellung",
    "step_recap": "Übersicht",
    "step_export": "Senden",
}

# Review d5204cc4 §3.2 (bold labels plain), plus the owner's sentence after the
# Zweck line (owner decision 2026-11-29). Version 2026-11-29b re-words three
# paragraphs for meaning (translation review 574f78a9): the opening, the
# storage sentence and the rights sentence; their legal content is unchanged.
_DE_NOTICE = (
    "{sender} möchte Ihnen Nachrichten, Dokumente und Präsentationen so schicken, "
    "wie es für Sie am besten passt. In diesem Formular können Sie angeben, wie Sie "
    "sie am liebsten erhalten.\n\n"
    "Verantwortlich: {controller}. Kontakt: {contact}.\n\n"
    "Zweck: Ihre Antworten dienen nur dazu, Texte anzupassen, die {sender} Ihnen "
    "schickt. {sender} kann Ihre Antworten auch in den KI-Werkzeugen seines "
    "Arbeitgebers verwenden, um Nachrichten an Sie vorzubereiten.\n\n"
    "Was aufbewahrt wird: Ihre Antworten, wann Sie begonnen und abgeschlossen haben, "
    "sowie Ihr Name und Ihre E-Mail-Adresse, falls Sie diese angeben. Die Daten "
    "werden auf dem Computer von {sender} in der Schweiz gespeichert.\n\n"
    "KI-Dienste: Um einen Text für Sie anzupassen, schickt {sender} den Text "
    "zusammen mit kurzen Schreibanweisungen, die aus Ihren Antworten abgeleitet "
    "sind (zum Beispiel «kurze Absätze mit Zwischentiteln»), an einen KI-Dienst: "
    "{providers}. Ihre Antworten werden nicht wörtlich übermittelt; der Text kann "
    "aber Ihren Namen enthalten. Die Anbieter bearbeiten die Daten in Irland und in "
    "den USA. Für Irland hat der Bundesrat einen angemessenen Datenschutz "
    "festgestellt; für die USA gelten die Standardvertragsklauseln der Anbieter "
    "(bei Google zusätzlich das Swiss-U.S. Data Privacy Framework). Die Dienste sind "
    "so eingestellt, dass sie diese Texte nicht zum Trainieren ihrer Modelle "
    "verwenden.\n\n"
    "Nichts verlässt diese Seite von selbst. Am Schluss erhalten Sie eine Datei "
    "und entscheiden selbst, ob Sie sie an {contact} senden.\n\n"
    "Wie lange: solange {sender} Ihnen solche Texte schickt, längstens 12 Monate "
    "nach dem letzten – oder bis Sie die Löschung verlangen.\n\n"
    "Ihre Rechte: Sie können jederzeit Auskunft darüber verlangen, was aufbewahrt "
    "wird, woher es stammt und an wen es weitergegeben wurde, und es berichtigen "
    "oder löschen lassen oder der Nutzung widersprechen. Schreiben Sie an "
    "{contact}. Sie können sich "
    "auch an den Eidgenössischen Datenschutz- und Öffentlichkeitsbeauftragten "
    "(EDÖB) wenden.\n\n"
    "Die Teilnahme ist freiwillig. Sie können jede Frage überspringen."
)

# Review d5204cc4 §3.3: the abroad sentence of the access-needs consent.
_DE_ACCESS = (
    "Bedürfnisse zur Barrierefreiheit können etwas über Ihre Gesundheit aussagen. "
    "Darum gibt es dafür eine eigene Einwilligung.\n\n"
    "Wozu: {sender} verwendet sie nur, damit Sie Texte leichter nutzen können – "
    "zum Beispiel mit grösserer Schrift oder einer Audio-Version.\n\n"
    "KI: Um die Texte anzupassen, werden Ihre Bedürfnisse zur Barrierefreiheit an "
    "die unter «Bevor Sie beginnen» genannten KI-Dienste ({providers}) "
    "weitergegeben – nur als Schreibanweisungen wie «grössere Schrift». Die "
    "Anbieter bearbeiten sie in Irland und in den USA mit den dort genannten "
    "Garantien.\n\n"
    "Freiwillig: Sie können diesen Teil leer lassen. Alles andere im Formular "
    "funktioniert trotzdem.\n\n"
    "Widerruf jederzeit möglich: Bitten Sie {sender} darum, oder kreuzen Sie auf "
    "einem neuen Formular von {sender} «Meine früher angegebenen Bedürfnisse zur "
    "Barrierefreiheit löschen» an. Diese werden dann gelöscht, auch aus dem "
    "Verlauf."
)

_DE_SCENARIO = (
    "Alle Beispiele geben dieselbe kurze Nachricht wieder: Das neue Buchungstool "
    "startet am 14. März statt am 28. Februar. Ein Fehler ist noch offen. Es "
    "kostet CHF 4000 mehr (etwa 5 %)."
)

_DE_SLIDERS: dict[str, tuple] = {
    "start_with": (
        "Was zuerst kommt",
        "Was möchten Sie zuerst lesen: den Hintergrund oder die Antwort?",
        "Beide sagen dasselbe. Nur die Reihenfolge ändert sich.",
        ("Zuerst etwas Hintergrund",
         "Die Tests des neuen Buchungstools haben einen Fehler gefunden, der noch "
         "offen ist. Deshalb verschiebt sich der Start vom 28. Februar auf den "
         "14. März, und es kostet CHF 4000 mehr (etwa 5 %). Bitte bestätigen Sie "
         "das neue Datum bis Freitag."),
        ("Zuerst die Antwort",
         "Bitte bestätigen Sie das neue Datum bis Freitag: Das Buchungstool startet "
         "neu am 14. März, nicht am 28. Februar. Die Tests haben einen Fehler "
         "gefunden, der noch offen ist, und es kostet CHF 4000 mehr (etwa 5 %)."),
        "zuerst den Hintergrund", "zuerst die Antwort",
        "Hintergrund oder Antwort zuerst: Beides passt für Sie.",
    ),
    "depth": (
        "Wie viele Details",
        "Wie viele Details möchten Sie in der Nachricht selbst?",
        "Nichts wird gelöscht. Was nicht in der Nachricht steht, kommt in einen "
        "Abschnitt «Details» am Schluss.",
        ("Das Wesentliche",
         "Das Buchungstool startet am 14. März statt am 28. Februar, weil ein "
         "Fehler noch offen ist. Es kostet CHF 4000 mehr (etwa 5 %).\n"
         "Details (am Schluss): die Testergebnisse, der offene Fehler, die Kosten "
         "im Einzelnen."),
        ("Alle Details",
         "Das Buchungstool startet am 14. März statt am 28. Februar. Die Tests "
         "fanden 3 Fehler in 200 Buchungen; 2 sind behoben. Durch den offenen "
         "Fehler gehen Buchungen verloren, die über Mitternacht hinausgehen. Mit "
         "den zusätzlichen CHF 4000 (etwa 5 %) werden zwei weitere Wochen Arbeit "
         "des Lieferanten bezahlt."),
        "das Wesentliche", "alle Details",
        "Das Wesentliche oder alle Details: Beides passt für Sie.",
    ),
    "shape": (
        "Fliesstext oder Aufzählung",
        "Möchten Sie Fliesstext oder Aufzählungspunkte?",
        "Auf beiden Seiten stehen dieselben Fakten.",
        ("Fliesstext",
         "Das neue Buchungstool startet jetzt am 14. März statt am 28. Februar. Ein "
         "Fehler ist noch offen, und es dauert zwei weitere Wochen, ihn zu beheben. "
         "Das kostet CHF 4000 mehr, also etwa 5 % des Budgets."),
        ("Aufzählungspunkte",
         "• Neuer Start: 14. März statt 28. Februar\n"
         "• Grund: Ein Fehler ist noch offen; die Behebung dauert zwei weitere "
         "Wochen\n"
         "• Kosten: CHF 4000 mehr, etwa 5 % des Budgets"),
        "Fliesstext", "Aufzählungspunkte",
        "Fliesstext oder Aufzählungspunkte: Beides passt für Sie.",
    ),
    "pace": (
        "Satzlänge",
        "Möchten Sie kurze oder längere Sätze?",
        "Beide enthalten dieselben Fakten. Nur die Sätze ändern sich.",
        ("Kurze Sätze, ein Fakt pro Satz",
         "Das Buchungstool startet später. Das neue Datum ist der 14. März, nicht "
         "der 28. Februar. Ein Fehler ist noch offen. Die Verschiebung kostet "
         "CHF 4000 mehr. Das sind etwa 5 %."),
        ("Längere Sätze, die Fakten miteinander verbinden",
         "Das Buchungstool startet am 14. März statt am 28. Februar, weil ein "
         "Fehler noch offen ist, und die Verschiebung kostet CHF 4000 mehr, also "
         "etwa 5 %."),
        "kurze Sätze", "längere Sätze",
        "Kurze oder längere Sätze: Beides passt für Sie.",
    ),
    "numbers": (
        "Zahlen",
        "Wie möchten Sie Zahlen lesen?",
        "Jede Zahl bleibt immer erhalten. Nur die Darstellung ändert sich.",
        ("Zahlen, anschaulich erklärt",
         "In den Tests hatten 3 von 200 Buchungen einen Fehler – etwa 1 von 70. "
         "2 Fehler sind jetzt behoben. Die Verschiebung kostet CHF 4000 mehr, etwa "
         "ein Zwanzigstel des Budgets (5 %)."),
        ("Genaue Zahlen",
         "In den Tests hatten 3 von 200 Buchungen einen Fehler (1,5 %). 2 Fehler "
         "sind jetzt behoben. Die Verschiebung kostet CHF 4000 mehr (5,0 % des "
         "Budgets von CHF 80'000)."),
        "anschaulich erklärte Zahlen", "genaue Zahlen",
        "Anschaulich erklärte oder genaue Zahlen: Beides passt für Sie.",
    ),
    "decisions": (
        "Optionen und Empfehlung",
        "Wenn etwas zu entscheiden ist: Was möchten Sie zuerst?",
        "Sie erhalten immer beides: die Optionen und eine Empfehlung.",
        ("Zuerst die Optionen",
         "Es gibt zwei Optionen. A: Start am 14. März mit behobenem Fehler; das "
         "kostet CHF 4000 mehr. B: Start am 28. Februar, der Fehler wird später "
         "behoben; bis dahin können nächtliche Buchungen verloren gehen. Wir "
         "empfehlen A."),
        ("Zuerst die Empfehlung",
         "Wir empfehlen den Start am 14. März mit behobenem Fehler; das kostet "
         "CHF 4000 mehr. Die andere Option: Start am 28. Februar, der Fehler wird "
         "später behoben; bis dahin können nächtliche Buchungen verloren gehen."),
        "zuerst die Optionen", "zuerst die Empfehlung",
        "Optionen oder Empfehlung zuerst: Beides passt für Sie.",
    ),
    "vocabulary": (
        "Wortwahl",
        "In Ihrem eigenen Fachgebiet: Alltagssprache oder Fachsprache?",
        "Stellen Sie sich vor, das Beispiel stammt aus Ihrem Fachgebiet. "
        "Ausserhalb Ihres Fachgebiets werden Fachbegriffe erklärt.",
        ("Alltagssprache",
         "Das Buchungstool startet zwei Wochen später, am 14. März. Ein Fehler ist "
         "noch offen: Buchungen über Mitternacht gehen verloren."),
        ("Fachsprache",
         "Der Go-live verschiebt sich um zwei Wochen auf den 14. März. Ein "
         "Blocker-Bug ist noch offen: Cross-Midnight-Buchungen werden verworfen."),
        "Alltagssprache in Ihrem Fachgebiet", "die Fachsprache Ihres Gebiets",
        "Alltagssprache oder Fachsprache: Beides passt für Sie.",
    ),
    "focus": (
        "Ein Thema oder der Überblick",
        "Wenn eine Nachricht mehrere Dinge betrifft: Wie soll sie aufgebaut sein?",
        "Beide nennen alles. Nur Reihenfolge und Gewichtung ändern sich.",
        ("Zuerst das Hauptthema",
         "Das Buchungstool startet am 14. März statt am 28. Februar, weil ein "
         "Fehler noch offen ist. Es kostet CHF 4000 mehr.\n"
         "Auch betroffen: die Schulungstermine und die Hilfeseite. Beide richten "
         "sich nach dem neuen Start."),
        ("Zuerst der Überblick",
         "Diese Nachricht betrifft drei Dinge: den Starttermin, die "
         "Schulungstermine und die Hilfeseite. Der Starttermin bestimmt die "
         "beiden anderen.\n"
         "Starttermin: 14. März statt 28. Februar, weil ein Fehler noch offen ist. "
         "Es kostet CHF 4000 mehr."),
        "zuerst das Hauptthema", "zuerst den Überblick",
        "Hauptthema oder Überblick zuerst: Beides passt für Sie.",
    ),
    "reasoning": (
        "Begründungen",
        "Möchten Sie die Begründung gleich nach jedem Punkt, oder zuerst nur die "
        "Punkte und die Begründungen am Schluss?",
        "Begründungen werden nie entfernt. Bei «Zuerst die Punkte» stehen sie am "
        "Schluss unter «Details».",
        ("Zuerst die Punkte, Begründungen am Schluss",
         "Wir verschieben den Start auf den 14. März. Wir halten das Budget ein.\n"
         "Details: Der Start verschiebt sich, weil ein Fehler noch offen ist. Das "
         "Budget wird eingehalten, weil unsere Reserve die zusätzlichen CHF 4000 "
         "deckt."),
        ("Jeder Punkt mit Begründung",
         "Wir verschieben den Start auf den 14. März, weil ein Fehler noch offen "
         "ist. Wir halten das Budget ein, weil unsere Reserve die zusätzlichen "
         "CHF 4000 deckt."),
        "zuerst die Punkte und die Begründungen am Schluss",
        "jeden Punkt mit seiner Begründung",
        "Begründungen am Schluss oder bei jedem Punkt: Beides passt für Sie.",
    ),
    "altitude": (
        "Schritte oder das grosse Ganze",
        "Was möchten Sie nach dem Hauptpunkt: die Schritte, oder warum es wichtig "
        "ist?",
        "Beide Nachrichten beginnen gleich. Achten Sie darauf, was an zweiter "
        "Stelle kommt.",
        ("Danach die Schritte",
         "Bitte testen Sie am Montag die Buchungen Ihres Teams. 1) Öffnen Sie das "
         "Tool. 2) Buchen Sie einen späten Termin. 3) Melden Sie jeden Fehler im "
         "Chat. Warum: Der 14. März hängt an einem letzten Fehler, und echte "
         "Buchungen finden ihn am schnellsten."),
        ("Danach das grosse Ganze",
         "Bitte testen Sie am Montag die Buchungen Ihres Teams. Der 14. März hängt "
         "an einem letzten Fehler, und echte Buchungen finden ihn am schnellsten. "
         "Schritte: Tool öffnen, einen späten Termin buchen, jeden Fehler im Chat "
         "melden."),
        "nach dem Hauptpunkt die Schritte", "nach dem Hauptpunkt das grosse Ganze",
        "Schritte oder das grosse Ganze danach: Beides passt für Sie.",
    ),
    "evidence": (
        "Zahlen oder ein Beispiel",
        "Was hilft Ihnen, einen Punkt schneller zu verstehen: die Zahlen dahinter "
        "oder ein echtes Beispiel?",
        "Sie erhalten beides. Es wird nur verwendet, was schon in der Nachricht "
        "steht. Nichts wird erfunden.",
        ("Zuerst die Zahlen",
         "Die Tests fanden 3 Fehler in 200 Buchungen (1,5 %); 2 sind behoben. Ein "
         "Beispiel: Eine Buchung von 23.30 bis 0.30 Uhr verschwand – das ist der "
         "Fehler, der noch offen ist."),
        ("Zuerst ein Beispiel",
         "In einem Test verschwand eine Buchung von 23.30 bis 0.30 Uhr. Das ist "
         "der eine Fehler, der noch offen ist. Insgesamt fanden die Tests 3 Fehler "
         "in 200 Buchungen (1,5 %); 2 sind behoben."),
        "zuerst die Zahlen", "zuerst ein Beispiel",
        "Zahlen oder Beispiel zuerst: Beides passt für Sie.",
    ),
    "certainty": (
        "Wo die Vorbehalte stehen",
        "Die meisten Nachrichten enthalten ein paar Vorbehalte. Wo sollen sie "
        "stehen?",
        "Nichts Unsicheres wird je weggelassen. Es geht nur darum, wo es steht.",
        ("Bei jedem Punkt",
         "Wir starten am 14. März, sofern der letzte Fehler bis Freitag behoben "
         "ist. Es kostet etwa CHF 4000 mehr, bis zu CHF 5000, falls wir "
         "zusätzliche Lizenzen brauchen."),
        ("Zuerst die Punkte, die Vorbehalte in einer Anmerkung",
         "Wir starten am 14. März. Es kostet CHF 4000 mehr.\n"
         "Anmerkung: Das Datum setzt voraus, dass der letzte Fehler bis Freitag "
         "behoben ist, und zusätzliche Lizenzen könnten die Kosten auf CHF 5000 "
         "erhöhen."),
        "die Vorbehalte bei jedem Punkt",
        "zuerst die Punkte und die Vorbehalte in einer Anmerkung",
        "Vorbehalte bei jedem Punkt oder in einer Anmerkung: Beides passt für Sie.",
    ),
    "framing": (
        "Risiko oder Chance zuerst",
        "Wenn eine Nachricht ein Risiko und eine Chance enthält: Was möchten Sie "
        "zuerst lesen?",
        "Sie erhalten immer beides, gleich gewichtet. Nur die Reihenfolge ändert "
        "sich.",
        ("Zuerst das Risiko",
         "Risiko: Ein Fehler ist noch offen und könnte uns nochmals verzögern. "
         "Chance: Mit den zwei zusätzlichen Wochen können wir den Kalender-Export "
         "einbauen, den sich Kundinnen und Kunden gewünscht haben."),
        ("Zuerst die Chance",
         "Chance: Mit den zwei zusätzlichen Wochen können wir den Kalender-Export "
         "einbauen, den sich Kundinnen und Kunden gewünscht haben. Risiko: Ein "
         "Fehler ist noch offen und könnte uns nochmals verzögern."),
        "zuerst das Risiko", "zuerst die Chance",
        "Risiko oder Chance zuerst: Beides passt für Sie.",
    ),
    "visuals": (
        "Worte oder ein Diagramm",
        "In Folien und Berichten: Zahlen in Worten oder ein kleines Diagramm?",
        "Ein Diagramm ersetzt nie die Zahlen.",
        ("In Worten",
         "Tests: 3 Fehler gefunden, 2 behoben, 1 noch offen.\n"
         "Fazit: Ein Fehler bleibt offen."),
        ("Ein kleines Diagramm",
         "Fazit: Ein Fehler bleibt offen."),
        "in Folien und Berichten Zahlen in Worten",
        "in Folien und Berichten ein kleines Diagramm",
        "Worte oder Diagramm: Beides passt für Sie.",
    ),
}
_DE_CHARTS = {"visuals": [{"label": "Gefunden", "value": 3},
                          {"label": "Behoben", "value": 2},
                          {"label": "Offen", "value": 1}]}

_DE_PRACTICAL: dict[str, tuple] = {
    "language": (
        "Sprachen",
        "Welche Sprachen lesen Sie?",
        "Wählen Sie eine oder mehrere. Setzen Sie die Sprache, in der {sender} "
        "Ihnen schreiben soll, an die erste Stelle.",
        {"effortless": "Mühelos", "fine": "Gut", "effort": "Mit Mühe"},
    ),
    "address_form": (
        "Anrede",
        "Wie möchten Sie von {sender} angesprochen werden?",
        "Nur für Sprachen mit einer formellen und einer informellen Anrede.",
        {"formal": "formell", "informal": "informell"},
    ),
    "length": (
        "Länge",
        "Wie lang soll eine Nachricht an Sie normalerweise sein?",
        "Was länger ist, kommt in einen Abschnitt «Details» am Schluss. So geht "
        "nichts verloren.",
        {"lt1": "Unter 1 Minute Lesezeit", "1to3": "1 bis 3 Minuten",
         "3to10": "3 bis 10 Minuten", "gt10": "Auch länger ist in Ordnung"},
    ),
    "formats": (
        "Formate",
        "Welche Formate erhalten Sie gerne?",
        "Pro Format: «Ja, gerne», «Ist in Ordnung» oder «Lieber nicht».",
        {"page": "Ein kurzer Text oder eine E-Mail", "long_doc": "Ein langes Dokument",
         "deck": "Folien", "audio": "Audio zum Anhören", "video": "Video",
         "chat": "Eine Chat-Nachricht", "call": "Ein Telefon- oder Videoanruf"},
    ),
    "access_needs": (
        "Barrierefreiheit",
        "Bedürfnisse zur Barrierefreiheit",
        "Freiwillig. Nur, wenn Ihnen etwas hilft, Texte besser zu nutzen.",
        {"audio_version": "Eine Audio-Version zum Anhören",
         "larger_text": "Texte, die auch in grosser Schrift funktionieren",
         "screen_reader": "Texte, die gut mit einem Screenreader funktionieren",
         "easy_language": "Leichte Sprache",
         "captions": "Alles Wichtige auch schriftlich, nie nur in Audio oder Video",
         "no_calls": "Ich kann keine Anrufe annehmen (zum Beispiel wegen "
                     "Schwierigkeiten beim Hören oder Sprechen)"},
    ),
}

# ── Français (fr-CH, « vous ») ──────────────────────────────────────────────

_FR_UI: dict[str, str] = {
    "doc_title": "Vos préférences de communication",
    "noscript": "Ce formulaire a besoin de JavaScript. Veuillez ouvrir le fichier dans un navigateur comme Firefox, Chrome, Edge ou Safari.",
    "step_of": "Étape {n} sur {total}",
    "next": "Suivant",
    "back": "Retour",
    "finish_now": "Terminer maintenant",
    "skip": "Je ne sais pas – passer",
    "skip_step": "Passer cette question",
    "either": "Les deux me conviennent",
    "a_bit": "Un peu",
    "clearly": "Nettement",
    "how_much": "À quel point préférez-vous cette version ?",
    "both_good": "Les deux sont bien écrites – il n'y a pas de meilleure réponse.",
    "scenario_title": "La nouvelle d'exemple",
    "scenario_again": "Revoir la nouvelle d'exemple",
    "need_strength": "Veuillez choisir « Un peu » ou « Nettement ».",
    "time_core": "La partie principale prend environ 5 minutes. Vous pouvez vous "
                 "arrêter après chaque question.",
    "intro_kept": "{sender} utilise ce que okuro, l'outil d'écriture, sait déjà "
                  "faire ; le reste est gardé pour plus tard.",
    "notice_title": "Avant de commencer",
    "agree": "J'accepte – commencer",
    "decline": "Non, merci",
    "declined_title": "C'est noté – merci.",
    "declined_body": "Rien n'a été enregistré. Vous pouvez fermer cette page.",
    "identity_title": "Qui êtes-vous ?",
    "identity_hint": "Pour que {sender} sache de qui viennent ces réponses.",
    "name_label": "Votre nom",
    "email_label": "Votre adresse e-mail (facultatif)",
    "email_hint": "Seulement pour distinguer des personnes qui portent le même nom.",
    "name_required": "Veuillez saisir votre nom.",
    "lang_pick_legend": "Choisissez vos langues",
    "lang_ranked": "Vos langues, dans l'ordre",
    "lang_first_note": "{sender} vous écrit dans la première.",
    "lang_comfort_legend": "{lang} : est-ce facile pour vous ?",
    "lang_up": "Monter {lang}",
    "lang_remove": "Retirer {lang}",
    "lang_other_label": "Autre langue (code, par exemple nl ou pt-BR)",
    "lang_add": "Ajouter",
    "lang_other_invalid": "Veuillez saisir un code de langue comme nl ou pt-BR.",
    "lang_max": "Vous pouvez choisir jusqu'à {max} langues.",
    "lang_need_comfort": "Veuillez indiquer pour chaque langue si elle est facile "
                         "pour vous.",
    "address_legend": "En {lang}",
    "fmt_preferred": "Oui, volontiers",
    "fmt_fine": "Ça me va",
    "fmt_never": "Plutôt pas",
    "fmt_note_no_calls": "Les appels sont maintenant sur « Plutôt pas », car vous avez "
                      "indiqué que vous ne pouvez pas prendre d'appels.",
    "fmt_note_audio_version": "L'audio est maintenant sur « Ça me va », car vous avez "
                      "demandé une version audio.",
    "access_agree": "J'accepte que {sender} garde et utilise les besoins que je coche.",
    "access_legend": "Mes besoins",
    "access_withdraw": "Supprimer les besoins que j'ai indiqués avant",
    "access_withdraw_hint": "Ils sont supprimés. Rien de nouveau n'est enregistré.",
    "gate_title": "Vous voulez affiner ?",
    "gate_body": "Encore 7 questions courtes, environ 3 minutes. Ou arrêtez ici – "
                 "vos réponses suffisent.",
    "gate_yes": "Oui, 7 de plus",
    "gate_no": "Non, aller au résumé",
    "recap_title": "Votre résumé",
    "recap_hint": "Veuillez le vérifier. Avec « Modifier », vous pouvez tout corriger.",
    "recap_change": "Modifier",
    "recap_change_label": "Modifier : {name}",
    "recap_back": "Retour au résumé",
    "recap_skipped": "{name} : passé.",
    "recap_empty": "Vous n'avez encore répondu à aucune question. C'est possible "
                   "aussi.",
    "recap_languages": "Langues : {list}.",
    "recap_address": "Forme d'adresse : {list}.",
    "recap_length": "Longueur : {value}.",
    "recap_formats_yes": "Formats que vous aimez : {list}.",
    "recap_formats_no": "Formats que vous préférez ne pas recevoir : {list}.",
    "recap_access": "Besoins : {list}.",
    "recap_access_withdraw": "Vos besoins indiqués avant seront supprimés.",
    "export_title": "Envoyer vos réponses",
    "export_hint": "Rien n'a encore quitté cette page. Téléchargez le fichier et "
                   "envoyez-le à {sender}.",
    "download": "Télécharger vos réponses",
    "download_done": "Téléchargé : {file}. Veuillez envoyer ce fichier à {sender}.",
    "copy_hint": "Vous ne trouvez pas le fichier ? Copiez le texte ci-dessous et "
                 "collez-le dans votre réponse à {sender}. Cela fonctionne tout "
                 "aussi bien.",
    "copy": "Copier le texte",
    "copied": "Copié – collez-le maintenant dans votre réponse.",
    "copy_failed": "La copie n'a pas fonctionné. Sélectionnez le texte et copiez-le "
                   "à la main.",
    "payload_label": "Vos réponses sous forme de texte",
    "thanks": "Merci !",
    "leave_warning": "Vos réponses ne sont pas encore enregistrées. Quitter quand "
                     "même ?",
    "chart_label": "Diagramme en barres : {list}",
    "step_notice": "Début",
    "step_identity": "Vous",
    "step_fine_tune": "Affiner",
    "step_recap": "Résumé",
    "step_export": "Envoyer",
}

# The 2026-11-04 DRAFT, unchanged (no reviewed French text yet, review d5204cc4
# §3.4): its abroad clause written out as it read then. A real person gets no
# form in French (peer.notices: 409 notice_language).
_FR_NOTICE = (
    "{sender} aimerait vous écrire d'une manière qui vous convient. Ce formulaire "
    "demande comment vous préférez recevoir des messages, des documents et des "
    "présentations.\n\n"
    "Qui demande : {sender} vous a envoyé ce formulaire et est responsable de vos "
    "réponses.\n\n"
    "Ce qui est gardé : vos réponses, quand vous avez commencé et terminé, ainsi "
    "que votre nom et votre adresse e-mail si vous les saisissez. {sender} peut "
    "utiliser des services d'IA pour adapter des textes pour vous, aux États-Unis "
    "(garanties encore à confirmer).\n\n"
    "Rien ne quitte cette page tout seul. À la fin, vous recevez un fichier et "
    "décidez vous-même de l'envoyer ou non à {sender}.\n\n"
    "Combien de temps : jusqu'à ce que vous demandiez leur suppression.\n\n"
    "Vos droits : vous pouvez demander à {sender} à tout moment de vous montrer ce "
    "qui est gardé, de le corriger ou de tout supprimer. Il suffit de répondre au "
    "message avec lequel ce formulaire est arrivé.\n\n"
    "La participation est volontaire. Vous pouvez passer chaque question."
)

_FR_ACCESS = (
    "Les besoins d'accessibilité peuvent dire quelque chose sur votre santé. C'est "
    "pourquoi ils ont leur propre accord.\n\n"
    "Pourquoi : {sender} les utilise seulement pour rendre les textes plus faciles "
    "à utiliser pour vous – par exemple un texte plus grand ou une version "
    "audio.\n\n"
    "IA : pour adapter les textes, vos besoins sont transmis à des services d'IA, "
    "aux États-Unis (garanties encore à confirmer).\n\n"
    "Facultatif : vous pouvez laisser cette partie vide. Tout le reste du "
    "formulaire fonctionne quand même.\n\n"
    "Retrait à tout moment : demandez-le à {sender}, ou cochez « Supprimer les "
    "besoins que j'ai indiqués avant » sur un nouveau formulaire de {sender}. Ils "
    "sont alors supprimés, y compris de l'historique."
)

_FR_SCENARIO = (
    "Tous les exemples racontent la même petite nouvelle : le nouvel outil de "
    "réservation démarre le 14 mars au lieu du 28 février. Une erreur est encore "
    "ouverte. Cela coûte CHF 4000 de plus (environ 5 %)."
)

_FR_SLIDERS: dict[str, tuple] = {
    "start_with": (
        "Ce qui vient d'abord",
        "Que voulez-vous lire en premier : le contexte ou la réponse ?",
        "Les deux disent la même chose. Seul l'ordre change.",
        ("D'abord un peu de contexte",
         "Les tests du nouvel outil de réservation ont trouvé une erreur encore "
         "ouverte. Le démarrage passe donc du 28 février au 14 mars, et cela coûte "
         "CHF 4000 de plus (environ 5 %). Merci de confirmer la nouvelle date "
         "d'ici vendredi."),
        ("D'abord la réponse",
         "Merci de confirmer la nouvelle date d'ici vendredi : l'outil de "
         "réservation démarre le 14 mars, et non le 28 février. Les tests ont "
         "trouvé une erreur encore ouverte, et cela coûte CHF 4000 de plus "
         "(environ 5 %)."),
        "d'abord un peu de contexte", "d'abord la réponse",
        "Contexte ou réponse d'abord : les deux vous conviennent.",
    ),
    "depth": (
        "Combien de détails",
        "Combien de détails voulez-vous dans le message lui-même ?",
        "Rien n'est supprimé. Ce qui n'est pas dans le message va dans une partie "
        "« Détails » à la fin.",
        ("L'essentiel",
         "L'outil de réservation démarre le 14 mars au lieu du 28 février, car une "
         "erreur est encore ouverte. Cela coûte CHF 4000 de plus (environ 5 %).\n"
         "Détails (à la fin) : les résultats des tests, l'erreur ouverte, le "
         "détail des coûts."),
        ("Tous les détails",
         "L'outil de réservation démarre le 14 mars au lieu du 28 février. Les "
         "tests ont trouvé 3 erreurs sur 200 réservations ; 2 sont corrigées. "
         "L'erreur ouverte efface les réservations qui passent minuit. Les "
         "CHF 4000 de plus (environ 5 %) paient deux semaines de travail "
         "supplémentaires du fournisseur."),
        "l'essentiel", "tous les détails",
        "L'essentiel ou tous les détails : les deux vous conviennent.",
    ),
    "shape": (
        "Texte suivi ou liste",
        "Voulez-vous un texte suivi ou des listes à puces ?",
        "Les mêmes faits des deux côtés.",
        ("Texte suivi",
         "Le nouvel outil de réservation démarre maintenant le 14 mars au lieu du "
         "28 février. Une erreur est encore ouverte, et la corriger prend deux "
         "semaines de plus. Cela coûte CHF 4000 de plus, soit environ 5 % du "
         "budget."),
        ("Liste à puces",
         "• Nouveau démarrage : 14 mars au lieu du 28 février\n"
         "• Raison : une erreur est encore ouverte ; la corriger prend deux "
         "semaines de plus\n"
         "• Coût : CHF 4000 de plus, environ 5 % du budget"),
        "un texte suivi", "des listes à puces",
        "Texte suivi ou liste à puces : les deux vous conviennent.",
    ),
    "pace": (
        "Longueur des phrases",
        "Voulez-vous des phrases courtes ou plus longues ?",
        "Les deux contiennent les mêmes faits. Seules les phrases changent.",
        ("Phrases courtes, un fait par phrase",
         "L'outil de réservation démarre plus tard. La nouvelle date est le "
         "14 mars, pas le 28 février. Une erreur est encore ouverte. Le retard "
         "coûte CHF 4000 de plus. C'est environ 5 %."),
        ("Phrases plus longues qui relient les faits",
         "L'outil de réservation démarre le 14 mars plutôt que le 28 février, car "
         "une erreur est encore ouverte, et le retard coûte CHF 4000 de plus, soit "
         "environ 5 %."),
        "des phrases courtes", "des phrases plus longues",
        "Phrases courtes ou plus longues : les deux vous conviennent.",
    ),
    "numbers": (
        "Chiffres",
        "Comment aimez-vous lire les chiffres ?",
        "Chaque chiffre est toujours gardé. Seule la présentation change.",
        ("Chiffres avec leur sens simple",
         "Dans les tests, 3 réservations sur 200 avaient une erreur – environ 1 sur "
         "70. 2 sont corrigées maintenant. Le retard coûte CHF 4000 de plus, "
         "environ un vingtième du budget (5 %)."),
        ("Chiffres exacts",
         "Dans les tests, 3 réservations sur 200 avaient une erreur (1,5 %). 2 sont "
         "corrigées maintenant. Le retard coûte CHF 4000 de plus (5,0 % du budget "
         "de CHF 80 000)."),
        "les chiffres avec leur sens simple", "les chiffres exacts",
        "Sens simple ou chiffres exacts : les deux vous conviennent.",
    ),
    "decisions": (
        "Options et recommandation",
        "Quand il faut décider, que voulez-vous en premier ?",
        "Vous recevez toujours les deux : les options et une recommandation.",
        ("D'abord les options",
         "Il y a deux options. A : démarrer le 14 mars avec l'erreur corrigée ; "
         "cela coûte CHF 4000 de plus. B : démarrer le 28 février et corriger "
         "l'erreur plus tard ; d'ici là, des réservations tardives peuvent se "
         "perdre. Nous recommandons A."),
        ("D'abord la recommandation",
         "Nous recommandons de démarrer le 14 mars avec l'erreur corrigée ; cela "
         "coûte CHF 4000 de plus. L'autre option : démarrer le 28 février et "
         "corriger l'erreur plus tard ; d'ici là, des réservations tardives "
         "peuvent se perdre."),
        "d'abord les options", "d'abord la recommandation",
        "Options ou recommandation d'abord : les deux vous conviennent.",
    ),
    "vocabulary": (
        "Mots",
        "Dans votre propre domaine : des mots de tous les jours ou les termes du "
        "métier ?",
        "Imaginez que l'exemple vient de votre domaine. Hors de votre domaine, les "
        "termes sont expliqués.",
        ("Mots de tous les jours",
         "L'outil de réservation démarre deux semaines plus tard, le 14 mars. Une "
         "erreur est encore ouverte : les réservations qui passent minuit se "
         "perdent."),
        ("Termes du métier",
         "Le go-live glisse de deux semaines au 14 mars. Un bug bloquant est "
         "encore ouvert : les réservations cross-midnight sont rejetées."),
        "des mots de tous les jours dans votre domaine", "les termes de votre métier",
        "Mots de tous les jours ou termes du métier : les deux vous conviennent.",
    ),
    "focus": (
        "Un sujet ou la vue d'ensemble",
        "Quand une nouvelle touche plusieurs choses, comment doit-elle être "
        "organisée ?",
        "Les deux mentionnent tout. Seuls l'ordre et le poids changent.",
        ("D'abord le sujet principal",
         "L'outil de réservation démarre le 14 mars au lieu du 28 février, car une "
         "erreur est encore ouverte. Cela coûte CHF 4000 de plus.\n"
         "Aussi concernées : les dates de formation et la page d'aide. Les deux "
         "suivent la nouvelle date de démarrage."),
        ("D'abord une vue d'ensemble",
         "Cette nouvelle touche trois choses : la date de démarrage, les dates de "
         "formation et la page d'aide. La date de démarrage fait bouger les deux "
         "autres.\n"
         "Date de démarrage : 14 mars au lieu du 28 février, car une erreur est "
         "encore ouverte. Cela coûte CHF 4000 de plus."),
        "d'abord le sujet principal", "d'abord une vue d'ensemble",
        "Sujet principal ou vue d'ensemble d'abord : les deux vous conviennent.",
    ),
    "reasoning": (
        "Raisons",
        "Voulez-vous la raison juste après chaque point, ou d'abord les points "
        "seuls et les raisons à la fin ?",
        "Les raisons ne sont jamais supprimées. Avec « D'abord les points », elles "
        "vont dans « Détails » à la fin.",
        ("D'abord les points, les raisons à la fin",
         "Nous repoussons le démarrage au 14 mars. Nous tenons le budget.\n"
         "Détails : le démarrage est repoussé car une erreur est encore ouverte. "
         "Le budget tient car les CHF 4000 de plus entrent dans notre réserve."),
        ("Chaque point avec sa raison",
         "Nous repoussons le démarrage au 14 mars, car une erreur est encore "
         "ouverte. Nous tenons le budget, car les CHF 4000 de plus entrent dans "
         "notre réserve."),
        "d'abord les points et les raisons à la fin", "chaque point avec sa raison",
        "Raisons à la fin ou avec chaque point : les deux vous conviennent.",
    ),
    "altitude": (
        "Les étapes ou le pourquoi",
        "Après le point principal, que voulez-vous ensuite : les étapes, ou "
        "pourquoi c'est important ?",
        "Les deux messages commencent de la même façon. Regardez ce qui vient en "
        "deuxième.",
        ("Ensuite les étapes",
         "Merci de tester lundi les réservations de votre équipe. 1) Ouvrez "
         "l'outil. 2) Réservez un créneau tardif. 3) Signalez toute erreur dans le "
         "chat. Pourquoi : le 14 mars dépend d'une dernière erreur, et de vraies "
         "réservations la trouvent le plus vite."),
        ("Ensuite le pourquoi",
         "Merci de tester lundi les réservations de votre équipe. Le 14 mars "
         "dépend d'une dernière erreur, et de vraies réservations la trouvent le "
         "plus vite. Étapes : ouvrir l'outil, réserver un créneau tardif, signaler "
         "toute erreur dans le chat."),
        "ensuite les étapes", "ensuite le pourquoi",
        "Étapes ou pourquoi ensuite : les deux vous conviennent.",
    ),
    "evidence": (
        "Chiffres ou exemple",
        "Qu'est-ce qui vous aide à comprendre un point plus vite : les chiffres "
        "derrière, ou un exemple réel ?",
        "Vous recevez les deux. Seul ce qui est déjà dans le message est utilisé. "
        "Rien n'est inventé.",
        ("D'abord les chiffres",
         "Les tests ont trouvé 3 erreurs sur 200 réservations (1,5 %) ; 2 sont "
         "corrigées. Par exemple, une réservation de 23 h 30 à 0 h 30 a disparu – "
         "c'est l'erreur encore ouverte."),
        ("D'abord un exemple",
         "Dans un test, une réservation de 23 h 30 à 0 h 30 a disparu. C'est la "
         "seule erreur encore ouverte. Au total, les tests ont trouvé 3 erreurs "
         "sur 200 réservations (1,5 %) ; 2 sont corrigées."),
        "d'abord les chiffres", "d'abord un exemple",
        "Chiffres ou exemple d'abord : les deux vous conviennent.",
    ),
    "certainty": (
        "Où vont les « si »",
        "La plupart des nouvelles contiennent quelques « si ». Où les voulez-vous ?",
        "Rien d'incertain n'est jamais omis. Il s'agit seulement de l'endroit où "
        "c'est écrit.",
        ("À côté de chaque point",
         "Nous démarrons le 14 mars, si la dernière erreur est corrigée d'ici "
         "vendredi. Cela coûte environ CHF 4000 de plus, jusqu'à CHF 5000 s'il "
         "faut des licences supplémentaires."),
        ("D'abord les points, les « si » dans une note",
         "Nous démarrons le 14 mars. Cela coûte CHF 4000 de plus.\n"
         "Note : la date suppose que la dernière erreur soit corrigée d'ici "
         "vendredi, et des licences supplémentaires pourraient porter le coût à "
         "CHF 5000."),
        "les « si » à côté de chaque point",
        "d'abord les points et les « si » dans une note",
        "« Si » à côté de chaque point ou dans une note : les deux vous conviennent.",
    ),
    "framing": (
        "Risque ou chance d'abord",
        "Quand une nouvelle contient un risque et une chance, que voulez-vous lire "
        "en premier ?",
        "Vous recevez toujours les deux, avec le même poids. Seul l'ordre change.",
        ("D'abord le risque",
         "Risque : une erreur est encore ouverte et pourrait nous retarder encore. "
         "Chance : les deux semaines de plus nous permettent d'ajouter l'export "
         "vers le calendrier que la clientèle a demandé."),
        ("D'abord la chance",
         "Chance : les deux semaines de plus nous permettent d'ajouter l'export "
         "vers le calendrier que la clientèle a demandé. Risque : une erreur est "
         "encore ouverte et pourrait nous retarder encore."),
        "d'abord le risque", "d'abord la chance",
        "Risque ou chance d'abord : les deux vous conviennent.",
    ),
    "visuals": (
        "Mots ou graphique",
        "Dans les présentations et les rapports : des chiffres en mots ou un petit "
        "graphique ?",
        "Un graphique ne remplace jamais les chiffres.",
        ("En mots",
         "Tests : 3 erreurs trouvées, 2 corrigées, 1 encore ouverte.\n"
         "À retenir : il reste une erreur."),
        ("Un petit graphique",
         "À retenir : il reste une erreur."),
        "les chiffres en mots dans les présentations et les rapports",
        "un petit graphique dans les présentations et les rapports",
        "Mots ou graphique : les deux vous conviennent.",
    ),
}
_FR_CHARTS = {"visuals": [{"label": "Trouvées", "value": 3},
                          {"label": "Corrigées", "value": 2},
                          {"label": "Ouvertes", "value": 1}]}

_FR_PRACTICAL: dict[str, tuple] = {
    "language": (
        "Langues",
        "Quelles langues lisez-vous ?",
        "Choisissez-en une ou plusieurs. Mettez en premier celle dans laquelle "
        "{sender} doit vous écrire.",
        {"effortless": "Sans effort", "fine": "Bien", "effort": "Avec effort"},
    ),
    "address_form": (
        "Forme d'adresse",
        "Comment souhaitez-vous que {sender} s'adresse à vous ?",
        "Seulement pour les langues qui ont une forme polie et une forme familière.",
        {"formal": "forme polie", "informal": "forme familière"},
    ),
    "length": (
        "Longueur",
        "Quelle longueur doit avoir, en général, un message pour vous ?",
        "Ce qui est plus long va dans une partie « Détails » à la fin. Ainsi, rien "
        "ne se perd.",
        {"lt1": "Moins d'une minute de lecture", "1to3": "1 à 3 minutes",
         "3to10": "3 à 10 minutes", "gt10": "Plus long, ça me va aussi"},
    ),
    "formats": (
        "Formats",
        "Quels formats aimez-vous recevoir ?",
        "Pour chacun : « Oui, volontiers », « Ça me va » ou « Plutôt pas ».",
        {"page": "Un texte court ou un e-mail", "long_doc": "Un long document",
         "deck": "Des diapositives", "audio": "De l'audio à écouter",
         "video": "Une vidéo", "chat": "Un message de chat",
         "call": "Un appel téléphonique ou vidéo"},
    ),
    "access_needs": (
        "Accessibilité",
        "Besoins d'accessibilité",
        "Facultatif. Seulement si quelque chose vous aide à utiliser les textes.",
        {"audio_version": "Une version audio à écouter",
         "larger_text": "Des textes qui fonctionnent aussi en grands caractères",
         "screen_reader": "Des textes qui fonctionnent bien avec un lecteur d'écran",
         "easy_language": "Un langage facile (FALC)",
         "captions": "Tout l'important aussi par écrit, jamais seulement en audio "
                     "ou en vidéo",
         "no_calls": "Je ne peux pas prendre d'appels (par exemple à cause de l'ouïe "
                     "ou de la parole)"},
    ),
}

# ── Italiano (it-CH, «Lei») ─────────────────────────────────────────────────

_IT_UI: dict[str, str] = {
    "doc_title": "Le sue preferenze di comunicazione",
    "noscript": "Questo formulario ha bisogno di JavaScript. Può aprire il file in un browser come Firefox, Chrome, Edge o Safari.",
    "step_of": "Passo {n} di {total}",
    "next": "Avanti",
    "back": "Indietro",
    "finish_now": "Concludi ora",
    "skip": "Non so – salta",
    "skip_step": "Salta questa domanda",
    "either": "Vanno bene entrambe",
    "a_bit": "Un po'",
    "clearly": "Decisamente",
    "how_much": "Quanto preferisce questa versione?",
    "both_good": "Sono scritte bene entrambe – non c'è una risposta migliore.",
    "scenario_title": "La notizia d'esempio",
    "scenario_again": "Mostra di nuovo la notizia d'esempio",
    "need_strength": "Manca la scelta: «Un po'» o «Decisamente».",
    "time_core": "La parte principale richiede circa 5 minuti. Può fermarsi dopo "
                 "ogni domanda.",
    "intro_kept": "{sender} usa ciò che okuro, lo strumento di scrittura, sa già "
                  "fare; il resto viene conservato per dopo.",
    "notice_title": "Prima di iniziare",
    "agree": "Accetto – iniziamo",
    "decline": "No, grazie",
    "declined_title": "Capito – grazie.",
    "declined_body": "Non è stato registrato nulla. Può chiudere questa pagina.",
    "identity_title": "Chi è lei?",
    "identity_hint": "Così {sender} sa di chi sono queste risposte.",
    "name_label": "Il suo nome",
    "email_label": "Il suo indirizzo e-mail (facoltativo)",
    "email_hint": "Solo per distinguere persone con lo stesso nome.",
    "name_required": "Manca il suo nome.",
    "lang_pick_legend": "Le sue lingue",
    "lang_ranked": "Le sue lingue, in ordine",
    "lang_first_note": "{sender} le scrive nella prima.",
    "lang_comfort_legend": "{lang}: quanto le è facile?",
    "lang_up": "Sposta {lang} in su",
    "lang_remove": "Rimuovi {lang}",
    "lang_other_label": "Altra lingua (codice, per esempio nl o pt-BR)",
    "lang_add": "Aggiungi",
    "lang_other_invalid": "Serve un codice di lingua come nl o pt-BR.",
    "lang_max": "Può scegliere fino a {max} lingue.",
    "lang_need_comfort": "Per ogni lingua manca ancora quanto le è facile.",
    "address_legend": "In {lang}",
    "fmt_preferred": "Sì, volentieri",
    "fmt_fine": "Va bene",
    "fmt_never": "Meglio di no",
    "fmt_note_no_calls": "Le chiamate ora sono su «Meglio di no», perché ha indicato "
                      "che non può rispondere a chiamate.",
    "fmt_note_audio_version": "L'audio ora è su «Va bene», perché ha chiesto una versione "
                      "audio.",
    "access_agree": "Accetto che {sender} conservi e usi le esigenze che seleziono.",
    "access_legend": "Le mie esigenze",
    "access_withdraw": "Elimina le esigenze che ho indicato prima",
    "access_withdraw_hint": "Vengono eliminate. Non viene salvato nulla di nuovo.",
    "gate_title": "Vuole regolare meglio?",
    "gate_body": "Ancora 7 domande brevi, circa 3 minuti. Oppure può fermarsi qui – "
                 "le risposte date bastano.",
    "gate_yes": "Sì, altre 7",
    "gate_no": "No, vai al riepilogo",
    "recap_title": "Il suo riepilogo",
    "recap_hint": "Può controllarlo? Con «Modifica» può correggere tutto.",
    "recap_change": "Modifica",
    "recap_change_label": "Modifica: {name}",
    "recap_back": "Torna al riepilogo",
    "recap_skipped": "{name}: domanda saltata.",
    "recap_empty": "Non ha ancora risposto a nessuna domanda. Va bene anche così.",
    "recap_languages": "Lingue: {list}.",
    "recap_address": "Come rivolgersi a lei: {list}.",
    "recap_length": "Lunghezza: {value}.",
    "recap_formats_yes": "Formati che le piacciono: {list}.",
    "recap_formats_no": "Formati che preferisce non ricevere: {list}.",
    "recap_access": "Esigenze: {list}.",
    "recap_access_withdraw": "Le esigenze indicate prima verranno eliminate.",
    "export_title": "Inviare le risposte",
    "export_hint": "Finora nulla ha lasciato questa pagina. Può scaricare il file e "
                   "inviarlo a {sender}.",
    "download": "Scarica le risposte",
    "download_done": "Scaricato: {file}. Ora può inviare questo file a {sender}.",
    "copy_hint": "Non trova il file? Può copiare il testo qui sotto e incollarlo "
                 "nella risposta a {sender}. Funziona allo stesso modo.",
    "copy": "Copia il testo",
    "copied": "Copiato – ora può incollarlo nella risposta.",
    "copy_failed": "La copia non ha funzionato. Può selezionare il testo e copiarlo "
                   "a mano.",
    "payload_label": "Le sue risposte come testo",
    "thanks": "Grazie!",
    "leave_warning": "Le risposte non sono ancora salvate. Uscire comunque?",
    "chart_label": "Grafico a barre: {list}",
    "step_notice": "Inizio",
    "step_identity": "Lei",
    "step_fine_tune": "Regolazione fine",
    "step_recap": "Riepilogo",
    "step_export": "Invio",
}

# The 2026-11-04 DRAFT, unchanged (no reviewed Italian text yet, review d5204cc4
# §3.4): its abroad clause written out as it read then. A real person gets no
# form in Italian (peer.notices: 409 notice_language).
_IT_NOTICE = (
    "{sender} vorrebbe scriverle nel modo più adatto a lei. Questo formulario "
    "chiede come preferisce ricevere messaggi, documenti e presentazioni.\n\n"
    "Chi chiede: {sender} le ha inviato questo formulario ed è responsabile delle "
    "sue risposte.\n\n"
    "Cosa viene conservato: le sue risposte, quando ha iniziato e finito, e il suo "
    "nome e indirizzo e-mail, se li inserisce. {sender} può usare servizi di IA per "
    "adattare i testi per lei, negli Stati Uniti (garanzie ancora da confermare).\n\n"
    "Nulla lascia questa pagina da solo. Alla fine riceve un file e decide lei se "
    "inviarlo a {sender}.\n\n"
    "Per quanto tempo: finché non ne chiede la cancellazione.\n\n"
    "I suoi diritti: può chiedere a {sender} in qualsiasi momento di mostrarle cosa "
    "viene conservato, di correggerlo o di cancellare tutto. Basta rispondere al "
    "messaggio con cui è arrivato questo formulario.\n\n"
    "La partecipazione è volontaria. Può saltare ogni domanda."
)

_IT_ACCESS = (
    "Le esigenze di accessibilità possono dire qualcosa sulla sua salute. Per "
    "questo hanno un consenso a parte.\n\n"
    "Perché: {sender} le usa solo per rendere i testi più facili da usare per lei – "
    "per esempio un testo più grande o una versione audio.\n\n"
    "IA: per adattare i testi, le sue esigenze vengono trasmesse a servizi di IA, "
    "negli Stati Uniti (garanzie ancora da confermare).\n\n"
    "Facoltativo: può lasciare vuota questa parte. Tutto il resto del formulario "
    "funziona comunque.\n\n"
    "Revoca in qualsiasi momento: basta chiederlo a {sender}, oppure selezionare "
    "«Elimina le esigenze che ho indicato prima» in un nuovo formulario di "
    "{sender}. Vengono allora eliminate, anche dalla cronologia."
)

_IT_SCENARIO = (
    "Tutti gli esempi raccontano la stessa piccola notizia: il nuovo strumento di "
    "prenotazione parte il 14 marzo invece del 28 febbraio. Un errore è ancora "
    "aperto. Costa CHF 4000 in più (circa il 5%)."
)

_IT_SLIDERS: dict[str, tuple] = {
    "start_with": (
        "Cosa viene prima",
        "Cosa vuole leggere per primo: il contesto o la risposta?",
        "Entrambe dicono la stessa cosa. Cambia solo l'ordine.",
        ("Prima un po' di contesto",
         "I test del nuovo strumento di prenotazione hanno trovato un errore ancora "
         "aperto. Per questo la partenza passa dal 28 febbraio al 14 marzo, e costa "
         "CHF 4000 in più (circa il 5%). Può confermare la nuova data entro "
         "venerdì?"),
        ("Prima la risposta",
         "Può confermare la nuova data entro venerdì? Lo strumento di prenotazione "
         "parte il 14 marzo, non il 28 febbraio. I test hanno trovato un errore "
         "ancora aperto, e costa CHF 4000 in più (circa il 5%)."),
        "prima un po' di contesto", "prima la risposta",
        "Contesto o risposta prima: per lei vanno bene entrambi.",
    ),
    "depth": (
        "Quanti dettagli",
        "Quanti dettagli vuole nel messaggio stesso?",
        "Non si cancella nulla. Ciò che non è nel messaggio va in una parte "
        "«Dettagli» alla fine.",
        ("L'essenziale",
         "Lo strumento di prenotazione parte il 14 marzo invece del 28 febbraio, "
         "perché un errore è ancora aperto. Costa CHF 4000 in più (circa il 5%).\n"
         "Dettagli (alla fine): i risultati dei test, l'errore aperto, i costi nel "
         "dettaglio."),
        ("Tutti i dettagli",
         "Lo strumento di prenotazione parte il 14 marzo invece del 28 febbraio. I "
         "test hanno trovato 3 errori su 200 prenotazioni; 2 sono corretti. "
         "L'errore aperto cancella le prenotazioni che passano la mezzanotte. I "
         "CHF 4000 in più (circa il 5%) pagano due settimane di lavoro in più del "
         "fornitore."),
        "l'essenziale", "tutti i dettagli",
        "L'essenziale o tutti i dettagli: per lei vanno bene entrambi.",
    ),
    "shape": (
        "Testo continuo o elenco",
        "Preferisce un testo continuo o un elenco puntato?",
        "Gli stessi fatti da entrambe le parti.",
        ("Testo continuo",
         "Il nuovo strumento di prenotazione ora parte il 14 marzo invece del "
         "28 febbraio. Un errore è ancora aperto, e correggerlo richiede altre due "
         "settimane. Questo costa CHF 4000 in più, cioè circa il 5% del budget."),
        ("Elenco puntato",
         "• Nuova partenza: 14 marzo invece del 28 febbraio\n"
         "• Motivo: un errore è ancora aperto; correggerlo richiede altre due "
         "settimane\n"
         "• Costo: CHF 4000 in più, circa il 5% del budget"),
        "un testo continuo", "un elenco puntato",
        "Testo continuo o elenco puntato: per lei vanno bene entrambi.",
    ),
    "pace": (
        "Lunghezza delle frasi",
        "Preferisce frasi brevi o più lunghe?",
        "Entrambe hanno gli stessi fatti. Cambiano solo le frasi.",
        ("Frasi brevi, un fatto per frase",
         "Lo strumento di prenotazione parte più tardi. La nuova data è il "
         "14 marzo, non il 28 febbraio. Un errore è ancora aperto. Il ritardo "
         "costa CHF 4000 in più. È circa il 5%."),
        ("Frasi più lunghe che collegano i fatti",
         "Lo strumento di prenotazione parte il 14 marzo anziché il 28 febbraio, "
         "perché un errore è ancora aperto, e il ritardo costa CHF 4000 in più, "
         "cioè circa il 5%."),
        "frasi brevi", "frasi più lunghe",
        "Frasi brevi o più lunghe: per lei vanno bene entrambe.",
    ),
    "numbers": (
        "Numeri",
        "Come preferisce leggere i numeri?",
        "Ogni numero resta sempre. Cambia solo il modo di presentarlo.",
        ("Numeri con il loro senso semplice",
         "Nei test, 3 prenotazioni su 200 avevano un errore – circa 1 su 70. 2 ora "
         "sono corrette. Il ritardo costa CHF 4000 in più, circa un ventesimo del "
         "budget (5%)."),
        ("Cifre esatte",
         "Nei test, 3 prenotazioni su 200 avevano un errore (1,5%). 2 ora sono "
         "corrette. Il ritardo costa CHF 4000 in più (5,0% del budget di "
         "CHF 80'000)."),
        "i numeri con il loro senso semplice", "le cifre esatte",
        "Senso semplice o cifre esatte: per lei vanno bene entrambi.",
    ),
    "decisions": (
        "Opzioni e raccomandazione",
        "Quando c'è da decidere, cosa vuole per primo?",
        "Riceve sempre entrambe: le opzioni e una raccomandazione.",
        ("Prima le opzioni",
         "Ci sono due opzioni. A: partire il 14 marzo con l'errore corretto; costa "
         "CHF 4000 in più. B: partire il 28 febbraio e correggere l'errore dopo; "
         "fino ad allora si possono perdere prenotazioni a tarda sera. "
         "Raccomandiamo A."),
        ("Prima la raccomandazione",
         "Raccomandiamo di partire il 14 marzo con l'errore corretto; costa "
         "CHF 4000 in più. L'altra opzione: partire il 28 febbraio e correggere "
         "l'errore dopo; fino ad allora si possono perdere prenotazioni a tarda "
         "sera."),
        "prima le opzioni", "prima la raccomandazione",
        "Opzioni o raccomandazione prima: per lei vanno bene entrambe.",
    ),
    "vocabulary": (
        "Parole",
        "Nel suo campo: parole di tutti i giorni o i termini tecnici del settore?",
        "L'esempio va letto come se venisse dal suo campo. Fuori dal suo campo, i "
        "termini vengono spiegati.",
        ("Parole di tutti i giorni",
         "Lo strumento di prenotazione parte due settimane più tardi, il 14 marzo. "
         "Un errore è ancora aperto: le prenotazioni che passano la mezzanotte si "
         "perdono."),
        ("Termini tecnici",
         "Il go-live slitta di due settimane al 14 marzo. Un bug bloccante è "
         "ancora aperto: le prenotazioni cross-midnight vengono scartate."),
        "parole di tutti i giorni nel suo campo", "i termini tecnici del suo settore",
        "Parole di tutti i giorni o termini tecnici: per lei vanno bene entrambi.",
    ),
    "focus": (
        "Un tema o il quadro d'insieme",
        "Quando una notizia tocca più cose, come deve essere organizzata?",
        "Entrambe nominano tutto. Cambiano solo l'ordine e il peso.",
        ("Prima il tema principale",
         "Lo strumento di prenotazione parte il 14 marzo invece del 28 febbraio, "
         "perché un errore è ancora aperto. Costa CHF 4000 in più.\n"
         "Riguarda anche: le date dei corsi e la pagina di aiuto. Entrambe seguono "
         "la nuova data di partenza."),
        ("Prima il quadro d'insieme",
         "Questa notizia tocca tre cose: la data di partenza, le date dei corsi e "
         "la pagina di aiuto. La data di partenza sposta le altre due.\n"
         "Data di partenza: 14 marzo invece del 28 febbraio, perché un errore è "
         "ancora aperto. Costa CHF 4000 in più."),
        "prima il tema principale", "prima il quadro d'insieme",
        "Tema principale o quadro d'insieme prima: per lei vanno bene entrambi.",
    ),
    "reasoning": (
        "Motivi",
        "Vuole il motivo subito dopo ogni punto, oppure prima solo i punti e i "
        "motivi alla fine?",
        "I motivi non vengono mai tolti. Con «Prima i punti» vanno nei «Dettagli» "
        "alla fine.",
        ("Prima i punti, i motivi alla fine",
         "Spostiamo la partenza al 14 marzo. Rispettiamo il budget.\n"
         "Dettagli: la partenza si sposta perché un errore è ancora aperto. Il "
         "budget regge perché i CHF 4000 in più rientrano nella nostra riserva."),
        ("Ogni punto con il suo motivo",
         "Spostiamo la partenza al 14 marzo, perché un errore è ancora aperto. "
         "Rispettiamo il budget, perché i CHF 4000 in più rientrano nella nostra "
         "riserva."),
        "prima i punti e i motivi alla fine", "ogni punto con il suo motivo",
        "Motivi alla fine o con ogni punto: per lei vanno bene entrambi.",
    ),
    "altitude": (
        "I passi o il perché",
        "Dopo il punto principale, cosa vuole subito dopo: i passi da fare, o "
        "perché è importante?",
        "Entrambi i messaggi iniziano allo stesso modo. Conta cosa viene al "
        "secondo posto.",
        ("Poi i passi",
         "Può testare lunedì le prenotazioni del suo team? 1) Apra lo strumento. "
         "2) Prenoti un orario tardo. 3) Segnali ogni errore nella chat. Perché: il "
         "14 marzo dipende da un ultimo errore, e le prenotazioni vere lo trovano "
         "prima."),
        ("Poi il perché",
         "Può testare lunedì le prenotazioni del suo team? Il 14 marzo dipende da "
         "un ultimo errore, e le prenotazioni vere lo trovano prima. Passi: aprire "
         "lo strumento, prenotare un orario tardo, segnalare ogni errore nella "
         "chat."),
        "poi i passi", "poi il perché",
        "Passi o perché subito dopo: per lei vanno bene entrambi.",
    ),
    "evidence": (
        "Numeri o esempio",
        "Cosa la aiuta a capire un punto più in fretta: i numeri dietro, o un "
        "esempio reale?",
        "Riceve entrambi. Si usa solo ciò che è già nel messaggio. Non si inventa "
        "nulla.",
        ("Prima i numeri",
         "I test hanno trovato 3 errori su 200 prenotazioni (1,5%); 2 sono "
         "corretti. Per esempio, una prenotazione dalle 23.30 alle 0.30 è sparita – "
         "è l'errore ancora aperto."),
        ("Prima un esempio",
         "In un test, una prenotazione dalle 23.30 alle 0.30 è sparita. È l'unico "
         "errore ancora aperto. In tutto, i test hanno trovato 3 errori su 200 "
         "prenotazioni (1,5%); 2 sono corretti."),
        "prima i numeri", "prima un esempio",
        "Numeri o esempio prima: per lei vanno bene entrambi.",
    ),
    "certainty": (
        "Dove vanno i «se»",
        "Quasi ogni notizia ha qualche «se». Dove li vuole?",
        "Nulla di incerto viene mai tralasciato. Si decide solo dove sta.",
        ("Accanto a ogni punto",
         "Partiamo il 14 marzo, se l'ultimo errore è corretto entro venerdì. Costa "
         "circa CHF 4000 in più, fino a CHF 5000 se servono licenze aggiuntive."),
        ("Prima i punti, i «se» in una nota",
         "Partiamo il 14 marzo. Costa CHF 4000 in più.\n"
         "Nota: la data richiede che l'ultimo errore sia corretto entro venerdì, e "
         "licenze aggiuntive potrebbero portare il costo a CHF 5000."),
        "i «se» accanto a ogni punto", "prima i punti e i «se» in una nota",
        "«Se» accanto a ogni punto o in una nota: per lei vanno bene entrambi.",
    ),
    "framing": (
        "Rischio o opportunità prima",
        "Quando una notizia contiene un rischio e un'opportunità, cosa vuole "
        "leggere per primo?",
        "Riceve sempre entrambi, con lo stesso peso. Cambia solo l'ordine.",
        ("Prima il rischio",
         "Rischio: un errore è ancora aperto e potrebbe farci ritardare di nuovo. "
         "Opportunità: le due settimane in più ci permettono di aggiungere "
         "l'esportazione nel calendario che la clientela ha chiesto."),
        ("Prima l'opportunità",
         "Opportunità: le due settimane in più ci permettono di aggiungere "
         "l'esportazione nel calendario che la clientela ha chiesto. Rischio: un "
         "errore è ancora aperto e potrebbe farci ritardare di nuovo."),
        "prima il rischio", "prima l'opportunità",
        "Rischio o opportunità prima: per lei vanno bene entrambi.",
    ),
    "visuals": (
        "Parole o grafico",
        "In presentazioni e rapporti: numeri a parole o un piccolo grafico?",
        "Un grafico non sostituisce mai i numeri.",
        ("A parole",
         "Test: 3 errori trovati, 2 corretti, 1 ancora aperto.\n"
         "In sintesi: resta un errore."),
        ("Un piccolo grafico",
         "In sintesi: resta un errore."),
        "i numeri a parole in presentazioni e rapporti",
        "un piccolo grafico in presentazioni e rapporti",
        "Parole o grafico: per lei vanno bene entrambi.",
    ),
}
_IT_CHARTS = {"visuals": [{"label": "Trovati", "value": 3},
                          {"label": "Corretti", "value": 2},
                          {"label": "Aperti", "value": 1}]}

_IT_PRACTICAL: dict[str, tuple] = {
    "language": (
        "Lingue",
        "Quali lingue legge?",
        "Una o più. Al primo posto la lingua in cui {sender} deve scriverle.",
        {"effortless": "Senza fatica", "fine": "Bene", "effort": "Con fatica"},
    ),
    "address_form": (
        "Come rivolgersi a lei",
        "Come vuole che {sender} si rivolga a lei?",
        "Solo per le lingue con una forma di cortesia e una forma confidenziale.",
        {"formal": "forma di cortesia", "informal": "forma confidenziale"},
    ),
    "length": (
        "Lunghezza",
        "Quanto deve essere lungo, di solito, un messaggio per lei?",
        "Ciò che è più lungo va in una parte «Dettagli» alla fine. Così non si "
        "perde nulla.",
        {"lt1": "Meno di 1 minuto di lettura", "1to3": "Da 1 a 3 minuti",
         "3to10": "Da 3 a 10 minuti", "gt10": "Anche più lungo va bene"},
    ),
    "formats": (
        "Formati",
        "Quali formati riceve volentieri?",
        "Per ognuno: «Sì, volentieri», «Va bene» o «Meglio di no».",
        {"page": "Un testo breve o un'e-mail", "long_doc": "Un documento lungo",
         "deck": "Diapositive", "audio": "Audio da ascoltare", "video": "Video",
         "chat": "Un messaggio in chat", "call": "Una chiamata telefonica o video"},
    ),
    "access_needs": (
        "Accessibilità",
        "Esigenze di accessibilità",
        "Facoltativo. Solo se qualcosa la aiuta a usare meglio i testi.",
        {"audio_version": "Una versione audio da ascoltare",
         "larger_text": "Testi che funzionano anche con caratteri grandi",
         "screen_reader": "Testi che funzionano bene con un lettore di schermo",
         "easy_language": "Lingua facile",
         "captions": "Tutto l'importante anche per iscritto, mai solo in audio o "
                     "video",
         "no_calls": "Non posso rispondere a chiamate (per esempio per l'udito o la "
                     "parola)"},
    ),
}


# ── reviewer notes ──────────────────────────────────────────────────────────

_COMMON_CHECKS = (
    "- THE PAIRS ARE THE INSTRUMENT. For each slider, read the two samples side "
    "by side: same facts, about the same length (depth excepted), equal writing "
    "quality, and only the named difference. A sample that reads better or "
    "worse than its partner biases the answer.\n"
    "- Labels must stay neutral-positive: 'one fact each', 'everyday words', "
    "'an example first' must not read as the weaker choice.\n"
    "- The notice and the access-needs consent are versioned consent texts: "
    "any change needs a new version (SELFFORM_NOTICE_VERSION / "
    "ACCESS_CONSENT_VERSION). A lawyer's check of the English source is open.\n"
)

_NOTES = {
    "en": (
        "UNREVIEWED new copy (F2 builder, 2026-11-01) — nobody has read it yet, "
        "so it stays reviewed=False until the owner does (critique M9). For the "
        "reviewer:\n" + _COMMON_CHECKS +
        "- Wording follows the critique §3 table; the six core samples it did not "
        "write (start_with, depth, shape, pace, numbers, decisions) are new.\n"
        "- vocabulary.high uses real software jargon on purpose (go-live, blocker bug, "
        "cross-midnight). Is it recognisable as 'field terms' to a non-IT "
        "respondent, or does it read as noise?\n"
        "- 'Either is fine' is stored as 3; 'Not sure — skip' stores nothing."
    ),
    "de": (
        "UNREVIEWED LLM translation (Opus, 2026-11-01), re-translated for meaning "
        "on 2026-11-29 (translation review 574f78a9 lists every string, before "
        "and after): formal 'Sie', de-CH. For the native reviewer:\n" + _COMMON_CHECKS +
        "- Locale de-CH: 'ss' never the sharp s, «» quotes, 80'000 with the Swiss "
        "apostrophe, times as '23.30 Uhr'.\n"
        "- Check each contrast survived: pace 'Kurze Sätze, ein Fakt pro Satz' vs "
        "'Längere Sätze, die Fakten miteinander verbinden'; certainty "
        "'Vorbehalte' (was «Wenns»; alternative «Wenn und Aber»); altitude 'das "
        "grosse Ganze' (was the calque 'das grössere Bild'); numbers 'Zahlen, "
        "anschaulich erklärt' (was 'Zahlen mit einfacher Bedeutung'); vocabulary "
        "'Alltagssprache' vs 'Fachsprache'; framing 'Chance' (alternative: "
        "'Gelegenheit').\n"
        "- vocabulary.high keeps the Denglish an IT team in Switzerland would "
        "use (Go-live, Blocker-Bug, Cross-Midnight-Buchungen). Too much?\n"
        "- 'Beides passt' for 'Either is fine'; 'Etwas' / 'Deutlich' for the "
        "strength step, shown in brackets in the summary ('Sie bevorzugen "
        "Fliesstext (etwas).'). Do they read as a small and a big preference?"
    ),
    "fr": (
        "UNREVIEWED LLM translation (Opus, 2026-11-01): formal 'vous', fr-CH. For "
        "the native reviewer:\n" + _COMMON_CHECKS +
        "- Locale fr-CH: « » with plain spaces (as the v1 survey), 80 000, "
        "'23 h 30'. Neutral vocabulary; 'clientèle' to stay epicene; 'Je ne sais "
        "pas' instead of a gendered 'Pas sûr·e'.\n"
        "- Check each contrast survived: framing 'chance' (alternative: "
        "'opportunité'); certainty « si »; easy_language as 'langage facile "
        "(FALC)' — right term for Switzerland?\n"
        "- vocabulary.high keeps IT jargon (go-live, bug bloquant, cross-midnight).\n"
        "- 'Un peu' / 'Nettement' for the strength step: a small and a big "
        "preference?"
    ),
    "it": (
        "UNREVIEWED LLM translation (Opus, 2026-11-01): formal 'Lei', it-CH, "
        "following the v1 survey's review lessons (no official-form imperatives; "
        "'può ...' or questions instead; lowercase lei/suo; 'formulario'). For "
        "the native reviewer:\n" + _COMMON_CHECKS +
        "- Locale it-CH: «» quotes, 80'000, times as '23.30'.\n"
        "- The sample messages themselves use imperatives where a real work "
        "message would ('Apra lo strumento'): that is the content, not the form "
        "speaking. Natural?\n"
        "- Check each contrast survived: framing 'opportunità'; certainty «se»; "
        "pace 'Frasi brevi, un fatto per frase' vs 'Frasi più lunghe che "
        "collegano i fatti'.\n"
        "- 'Vanno bene entrambe' for 'Either is fine'; 'Un po'' / 'Decisamente' "
        "for the strength step."
    ),
}


def _build(lang: str, label: str, ui: dict[str, str], notice: str, access: str,
           scenario: str, sliders: dict[str, tuple], charts: dict[str, list],
           practical: dict[str, tuple], pattern: str, *,
           versions: tuple[str, str] = (SELFFORM_NOTICE_VERSION, ACCESS_CONSENT_VERSION),
           ) -> Catalogue:
    a_bit, clearly = ui["a_bit"].lower(), ui["clearly"].lower()
    return Catalogue(
        lang=lang,
        reviewed=False,
        note=_NOTES[lang],
        ui=dict(ui),
        notice=notice,
        notice_version=versions[0],
        access_consent=access,
        access_consent_version=versions[1],
        scenario=scenario,
        practical=_practical(practical),
        sliders=_sliders(sliders, charts),
        recap=_recap(sliders, pattern, a_bit, clearly),
        address_words={k: dict(v) for k, v in ADDRESS_WORDS.items()},
        label=label,
    )


CATALOGUES: dict[str, Catalogue] = {
    "en": _build("en", "English", _EN_UI, _EN_NOTICE, _EN_ACCESS, _EN_SCENARIO,
                 _EN_SLIDERS, _EN_CHARTS, _EN_PRACTICAL, "You prefer {x} ({w})."),
    "de": _build("de", "Deutsch", _DE_UI, _DE_NOTICE, _DE_ACCESS, _DE_SCENARIO,
                 _DE_SLIDERS, _DE_CHARTS, _DE_PRACTICAL, "Sie bevorzugen {x} ({w})."),
    # No reviewed text in fr / it yet: they keep the 2026-11-04 draft.
    "fr": _build("fr", "Français", _FR_UI, _FR_NOTICE, _FR_ACCESS, _FR_SCENARIO,
                 _FR_SLIDERS, _FR_CHARTS, _FR_PRACTICAL, "Vous préférez {x} ({w}).",
                 versions=(_DRAFT_NOTICE_VERSION, _DRAFT_ACCESS_VERSION)),
    "it": _build("it", "Italiano", _IT_UI, _IT_NOTICE, _IT_ACCESS, _IT_SCENARIO,
                 _IT_SLIDERS, _IT_CHARTS, _IT_PRACTICAL, "Preferisce {x} ({w}).",
                 versions=(_DRAFT_NOTICE_VERSION, _DRAFT_ACCESS_VERSION)),
}


def catalogue(lang: str | None = None) -> Catalogue:
    """A language's catalogue; an unknown or regional code falls back.

    ``de-CH`` resolves to ``de``; an unknown code to English. Falling back
    rather than raising matches v1: the fallback is visible in the returned
    ``lang``, so a caller that cares can tell.
    """
    key = (lang or DEFAULT_LANGUAGE).lower().split("-")[0]
    return CATALOGUES.get(key) or CATALOGUES[DEFAULT_LANGUAGE]


def filled(text: str, lang: str, responsible: str | None = None) -> str:
    """``{providers}`` and ``{controller}`` filled from the notice registry —
    what the person reads (``{sender}`` and ``{contact}`` stay for
    selfform.form() to fill, per form).

    ``responsible`` (per form) is who the controller line names: the owner's
    name, role and company (peer.sender.owner_sender). It fills the line's
    own ``{sender}`` only, so the role and company stand once, in the
    "Responsible:" line. None keeps that ``{sender}`` — the text the digest
    pins, and what a form without a responsible line shows."""
    from okuro.peer.notices import controller_text, providers_text

    if "{controller}" in text:
        line = controller_text(lang)
        if responsible is not None:
            line = line.replace("{sender}", responsible)
        text = text.replace("{controller}", line)
    return text.replace("{providers}", providers_text())


def _digest(field_name: str, version: str) -> str:
    # Over the FILLED text of every catalogue that carries ``version``: a
    # changed provider or controller line in peer.notices is a changed consent
    # text, so the pin forces a new version.
    body = {k: filled(getattr(c, field_name), k) for k, c in sorted(CATALOGUES.items())
            if getattr(c, f"{field_name}_version") == version}
    raw = json.dumps(body, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def notice_digest(version: str = SELFFORM_NOTICE_VERSION) -> str:
    """Fingerprint of the notice text ``version`` names, in every language
    that carries it — pinned to that version."""
    return _digest("notice", version)


def access_consent_digest(version: str = ACCESS_CONSENT_VERSION) -> str:
    """Fingerprint of the access-needs consent ``version`` names — pinned."""
    return _digest("access_consent", version)


_WORD = re.compile(r"\w+(?:['’]\w+)*", re.UNICODE)


def word_count(lang: str) -> int:
    """Respondent-facing words in one catalogue (for the review effort)."""
    cat = CATALOGUES[lang]
    texts: list[str] = [*cat.ui.values(), cat.notice, cat.access_consent, cat.scenario]
    for p in cat.practical.values():
        texts += [p["name"], p["title"], p["hint"], *p["options"].values()]
    for s in cat.sliders.values():
        texts += [s["name"], s["question"], s["hint"]]
        for pole in ("low", "high"):
            texts += [s[pole]["label"], s[pole]["sample"]]
            texts += [bar["label"] for bar in s[pole].get("chart", [])]
    for lines in cat.recap.values():
        texts += list(lines.values())
    return sum(len(_WORD.findall(t)) for t in texts)


# Every registry key must have copy, in both directions — checked at import so
# a new registry slider or practical key fails loudly instead of rendering an
# empty card. (The tests check the same; this makes the module refuse to load.)
for _cat in CATALOGUES.values():
    if set(_cat.sliders) != set(R.slider_keys()) or \
            set(_cat.practical) != set(R.SELFFORM_PRACTICAL_KEYS):
        raise RuntimeError(f"selfform catalogue {_cat.lang!r} does not cover the "
                           "registry's slider and practical keys exactly.")


__all__ = [
    "ACCESS_CONSENT_VERSION", "ACCESS_CONSENT_VERSIONS", "ADDRESS_WORDS",
    "CATALOGUES", "Catalogue", "DEFAULT_LANGUAGE", "LANGUAGES",
    "LANGUAGE_CHOICES", "PLACEHOLDERS", "SELFFORM_NOTICE_VERSION",
    "SELFFORM_NOTICE_VERSIONS", "access_consent_digest", "catalogue", "filled",
    "notice_digest", "word_count",
]
