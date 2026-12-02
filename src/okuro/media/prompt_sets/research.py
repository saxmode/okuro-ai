# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Prompt research (owner 2026-11-03): before a list run writes its
#   prompts, okuro looks up what the run's key phrases mean — "Scandinavian
#   hairpiece", "Peruvian hairpiece" — so the prompt writer works from what
#   the web says, not from its own idea of the words. On per Prompt
#   (Prompt.research). A phrase is a list value with the words that follow its
#   slot in the Prompt (up to a joining word, a comma or the next slot). What
#   was found is kept per phrase in the scope's store (an isolation keeps its
#   own) and every later run reuses it. Inside an isolated scope the search
#   words leave the computer: the run's proposal lists them first and the
#   owner's yes covers exactly them (owner decision A); each passes the
#   scope's word check, and only the bundled SearXNG is asked (no account key).
#   Since 2026-11-04 the store (ROUNDS, never overwritten), the search, the
#   writer's summary and deepening live in media/research — every Make
#   researches; this module keeps how a LIST RUN finds its phrases.
# index: STOP / MAX_* | phrases_of | phrases_of_rows | list_of (phrase -> its list)
#        | known | pending | research | facts_used / facts_for (latest round +
#        which) | SUMMARY_INSTRUCTION / key_of (from media/research)
# AGENT_HEADER_END -->
"""Prompt research: what a list run's phrases mean, looked up before writing."""

from __future__ import annotations

import logging
import re
from typing import Callable, Iterable, Mapping, Optional

log = logging.getLogger("okuro.media.prompt_sets.research")

#: Words that end a phrase after a slot ("a {style} hairpiece IN {place}").
STOP = frozenset({
    "a", "an", "and", "at", "by", "for", "from", "in", "into", "near", "of", "on", "or",
    "over", "the", "to", "under", "while", "with", "without", "wearing", "holding",
})
#: At most this many words of the Prompt follow the value in a phrase.
MAX_WORDS_AFTER = 3
#: At most this many phrases are looked up for one run (the rest go without).
MAX_PHRASES = 60
#: Search results read per phrase.
RESULTS = 5

from okuro.media.research import SUMMARY_INSTRUCTION, key_of  # noqa: E402 — one home
_WORD = re.compile(r"[\w'’-]+|[^\w\s]", re.UNICODE)


def _seg(seg) -> tuple[Optional[str], Optional[str]]:
    if isinstance(seg, Mapping):
        return seg.get("text"), seg.get("set")
    return getattr(seg, "text", None), getattr(seg, "set", None)


def _segments(prompt) -> list:
    if isinstance(prompt, Mapping):
        return list(prompt.get("segments") or [])
    return list(getattr(prompt, "segments", None) or [])


def phrases_of(prompt, values: Mapping) -> list[str]:
    """The phrases of one row: each slot's value with the Prompt's words that
    follow the slot — up to :data:`MAX_WORDS_AFTER`, stopping at a joining
    word (:data:`STOP`), a punctuation mark or the next slot. A slot holding
    several values gives a phrase each. In the order they stand."""
    segs = _segments(prompt)
    out: list[str] = []
    for i, seg in enumerate(segs):
        _text, sid = _seg(seg)
        if not sid:
            continue
        raw = values.get(sid)
        vals = raw if isinstance(raw, (list, tuple)) else [raw]
        after: list[str] = []
        nxt = _seg(segs[i + 1]) if i + 1 < len(segs) else (None, None)
        if nxt[0] and not nxt[1]:
            for w in _WORD.findall(nxt[0]):
                if not re.match(r"[\w'’-]", w) or w.lower() in STOP:
                    break
                after.append(w)
                if len(after) >= MAX_WORDS_AFTER:
                    break
        for v in vals:
            phrase = " ".join([str(v).strip(), *after]).strip() if v is not None else ""
            if phrase and key_of(phrase) not in {key_of(p) for p in out}:
                out.append(phrase)
    return out


def phrases_of_rows(prompt, rows: Iterable[Mapping]) -> list[str]:
    """Every distinct phrase of these rows (``values`` each), in row order,
    at most :data:`MAX_PHRASES`."""
    seen: dict[str, str] = {}
    for r in rows:
        for p in phrases_of(prompt, r.get("values") or {}):
            seen.setdefault(key_of(p), p)
            if len(seen) >= MAX_PHRASES:
                return list(seen.values())
    return list(seen.values())


def list_of(prompt, rows: Iterable[Mapping]) -> dict[str, str]:
    """``{phrase key: list id}`` — the list whose value made each phrase
    (a round names it: a list can be told researched)."""
    segs = _segments(prompt)
    sets = prompt.get("sets") if isinstance(prompt, Mapping) else getattr(prompt, "sets", None)
    lists = {}
    for st in sets or []:
        sid = st.get("id") if isinstance(st, Mapping) else getattr(st, "id", None)
        lid = st.get("list") if isinstance(st, Mapping) else getattr(st, "list", None)
        if sid and lid:
            lists[sid] = lid
    out: dict[str, str] = {}
    for r in rows:
        values = r.get("values") or {}
        for i, seg in enumerate(segs):
            _t, sid = _seg(seg)
            if not sid or sid not in lists:
                continue
            one = {sid: values.get(sid)}
            only = {"segments": segs[i:i + 2]}
            for p in phrases_of(only, one):
                out.setdefault(key_of(p), lists[sid])
    return out


# The store, the search and the writer live in media/research (every Make
# researches since 2026-11-03); a list run keeps its own phrase rule above.

def known(phrases: Iterable[str], *, db=None) -> dict[str, Optional[str]]:
    """``{key: latest description}`` of the phrases already looked up
    (None = the search said nothing usable)."""
    from okuro.media import research as core

    return core.known(phrases, db=db)


def pending(phrases: Iterable[str], *, db=None) -> list[str]:
    """The phrases not looked up yet — what a run would search for."""
    from okuro.media import research as core

    return core.pending(phrases, db=db)


def research(phrases: Iterable[str], *, db=None,
             search: Optional[Callable[[str], tuple[list[dict], str]]] = None,
             summarize: Optional[Callable[[str, list[dict]], tuple[Optional[str], str]]] = None,
             list_of: Optional[dict] = None) -> dict:
    """Round 1 of every phrase not looked up yet (media/research.research):
    inside an isolated scope each phrase first passes the scope's word check;
    one failing phrase never stops the others. ``{"searched", "found",
    "refused", "failed", "rounds"}``."""
    from okuro.media import research as core

    return core.research(phrases, db=db, search=search, summarize=summarize, list_of=list_of)


def facts_used(prompt, values: Mapping, *, db=None) -> tuple[list[str], list[dict]]:
    """``(notes, used)`` of one row: ``"phrase: description"`` of the LATEST
    round of each of its phrases that was looked up and described, and which
    round each came from. Empty when the Prompt does not research."""
    from okuro.media import research as core

    on = prompt.get("research") if isinstance(prompt, Mapping) else getattr(prompt, "research",
                                                                            False)
    if not on:
        return [], []
    return core.notes(phrases_of(prompt, values), db=db)


def facts_for(prompt, values: Mapping, *, db=None) -> list[str]:
    """The research notes one row's writer gets (:func:`facts_used`)."""
    return facts_used(prompt, values, db=db)[0]


__all__ = ["MAX_PHRASES", "MAX_WORDS_AFTER", "RESULTS", "STOP", "SUMMARY_INSTRUCTION", "facts_for",
           "facts_used", "key_of", "known", "list_of", "pending", "phrases_of", "phrases_of_rows",
           "research"]
