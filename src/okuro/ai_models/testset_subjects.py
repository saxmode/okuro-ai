# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Owner rule 2026-10-16 ("no children - rest is allowed", memory
#          0958f513): a TEST input never names a child or a minor as its
#          subject, for any model and any Module. ONE deterministic word check
#          every test path shares — the test-set reader (`okuro recipes
#          test-items`), the test_batch job's args (plan contract + job start),
#          the run path after the translation (media/module_runner, test runs
#          only) and the onboarding audit. It is about SUBJECTS, not nudity:
#          adults, adult nudity and everything else pass. A Make is not
#          checked (the owner has not decided that), except one whose prompt
#          the local prompt assistant wrote (media/module_runner).
# index: CAUSE | RULE | RUN_REFUSED | MinorSubject (ValueError, typed permanent) |
#        minor_subjects (text -> the words, as written) | refusal |
#        check_texts
# AGENT_HEADER_END -->
"""Test subjects: no child and no minor in a test input.

English and German words (the languages okuro's test sets and its owner use),
with their inflections, matched on word boundaries and case-insensitively. A
Recipe translator writes English, so the same English list also reads the words
the model would get, whatever language the input was in.

Two German words are also adjectives ("eine junge Frau" = a young WOMAN,
"jugendlicher Charme"): they count only in their noun form — capitalised and
not followed by a capitalised word. Two English look-alikes are left out on
purpose: the singular "minor" ("in A minor", "a minor scratch"; the plural
"minors" counts) and "baby" in a colour or object name ("baby blue", "baby
grand"). What the check cannot see — start pictures, other languages in an
untranslated Recipe, compounds such as "Kinderwagen", words like "son" or
"pupil" — is the instruction's rule, not this check.
"""

from __future__ import annotations

import re
from typing import Iterable

#: the permanent failure cause of a refused test (jobs/failure.py)
CAUSE = "minor_subject"
#: the rule in the words every refusal ends with
RULE = ("test inputs never depict children or minors, for any model — when a test needs "
        "a person, it is an adult")
#: the head of a test run the runner refused for its words (media/module_runner
#: writes it into the run's error; the onboarding audit finds it there)
RUN_REFUSED = "test run refused before anything was sent"

_EN = (r"child(?:ren)?", r"kids?", r"kidd(?:o|ie)s?", r"boys?", r"girls?",
       r"school(?:child(?:ren)?|kids?|boys?|girls?)", r"toddlers?", r"bab(?:y|ies)",
       r"infants?", r"newborns?", r"(?:pre-?)?teens?", r"teenagers?", r"teenaged?",
       r"minors", r"under-?age", r"adolescents?", r"youngsters?")
_DE = (r"kind(?:e|es|er|ern)?", r"kleinkind(?:er|ern)?", r"schulkind(?:er|ern)?",
       r"m(?:ä|ae)dchen", r"jungs", r"bub(?:en)?", r"knaben?", r"babys",
       r"s(?:ä|ae)uglinge?n?", r"teenies?", r"minderj(?:ä|ae)hrige[rn]?")
#: German words that are also adjectives: the noun form only
_DE_NOUN = r"(?:Junge|Jungen|Jugendliche|Jugendlicher|Jugendlichen)"

_WORDS = re.compile(r"(?<![\w-])(?:" + "|".join(_EN + _DE) + r")(?![\w])", re.I)
_NOUNS = re.compile(r"(?<![\w-])" + _DE_NOUN + r"(?![\w])(?!\s+[A-ZÄÖÜ])")
#: "baby" in a colour or object name is not a baby
_NOT_A_BABY = re.compile(r"\bbaby[\s-]+(?:blue|pink|grand|breath)\b|\bbaby's\s+breath\b", re.I)


class MinorSubject(ValueError):
    """A test input names a child or a minor. Typed where it is raised
    (jobs/failure.typed): permanent — the same words are refused again."""

    error_class = "permanent"
    error_cause = CAUSE


def minor_subjects(text: str) -> list[str]:
    """The words of ``text`` that name a child or a minor, as written, each
    once, in the order they first appear. ``[]`` when there is none."""
    text = _NOT_A_BABY.sub(lambda m: " " * len(m.group(0)), str(text or ""))
    found = sorted([(m.start(), m.group(0)) for rx in (_WORDS, _NOUNS) for m in rx.finditer(text)])
    out: list[str] = []
    for _, word in found:
        if word.lower() not in {w.lower() for w in out}:
            out.append(word)
    return out


def refusal(hits: Iterable[tuple[str, list[str]]]) -> MinorSubject:
    """The plain refusal for ``(where, words)`` pairs, e.g. ``("item 3",
    ["Kinder"])`` -> "... item 3 ('Kinder') ..."."""
    named = "; ".join(f"{where} ({', '.join(repr(w) for w in words)})" for where, words in hits)
    return MinorSubject(f"a test input names a child or a minor: {named} — {RULE}; rewrite "
                        f"it with adults")


def check_texts(texts: Iterable[tuple[str, str]]) -> None:
    """Raise :class:`MinorSubject` naming every ``(where, text)`` whose text
    names a child or a minor; return quietly when none does."""
    hits = [(where, words) for where, text in texts for words in [minor_subjects(text)] if words]
    if hits:
        raise refusal(hits)


__all__ = ["CAUSE", "MinorSubject", "RULE", "RUN_REFUSED", "check_texts", "minor_subjects",
           "refusal"]
