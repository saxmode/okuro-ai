# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Quotes from a model's research report — model shelf M4a (owner
#          decision A, 2026-10-20 08:35: okuro QUOTES candidate good-at lines
#          verbatim from the linked report, with a section link; the owner
#          confirms or trims them). Pure text rules, no store and no language
#          model: the report's markdown is cut into its prose runs (bullets,
#          paragraphs, table cells; never a heading, a code block or a table
#          rule), each run into sentences, and every quote is a SLICE of the
#          report — an exact, char-for-char substring, so nothing is
#          paraphrased or stitched. A quote carries the heading it stands
#          under and that heading's anchor. Which sentences name a strength is
#          a word rule (STRENGTH); a report where none does offers all its
#          sentences.
# index:
#   LINE_MAX / MIN_WORDS / STRENGTH
#   def plain               (a text as a line is compared with a report: case,
#                            spacing and markdown marks ignored — shelf_facts'
#                            check of a confirmed line reads it too)
#   def sentences           (every quotable sentence: [{text, section, anchor}])
#   def candidates          (the strength sentences, else every sentence)
#   def place               ({section, anchor} of where a line stands)
# AGENT_HEADER_END -->
"""Quotes from a research report: its own sentences, char for char.

A research report is markdown. :func:`sentences` walks it line by line:
a heading opens a section (its anchor is the id okuro's web UI gives that
heading when it renders the report — :func:`_slug`); a fenced code block, a horizontal rule and a
table's rule row are skipped; a bullet, numbered item or quote line starts a
prose run after its marker, a plain line continues the run above it (a
wrapped paragraph), and every table cell is a run of its own. A run is cut
into sentences at ``.``, ``!`` or ``?`` followed by a space — not after a
common abbreviation ("e.g.") or before a lower-case word. A sentence over
:data:`LINE_MAX` is offered by its clauses (cut at ``;`` or a spaced dash)
that fit; one under :data:`MIN_WORDS` words of letters (outside code
spans) is no quote — a size, a file name or a path alone is not prose. Every quote is
``body[start:end]`` of the report, so it is the report's own text, inline
marks (``**``, backticks) included.
"""

from __future__ import annotations

import re
from typing import Iterator, Optional

#: a quote the owner confirms in one click is at most this long (the
#: research link's own limit, shelf_facts.LINE_MAX)
LINE_MAX = 200
#: a quote has at least this many words — words of letters, outside code
#: spans (a number, a size, a file name, a path or a link is no word)
MIN_WORDS = 3
#: a sentence that names a strength — the words a research report uses for
#: what a model does well
STRENGTH = re.compile(
    r"\b(?:good|great|best|strong(?:est)?)\s+(?:at|for|in|with)\b"
    r"|\bexcel(?:s|led|lent|ling)?\b|\bstrengths?\b|\bwell[- ]suited\b|\bideal\s+for\b"
    r"|\bshines?\b|\boutperform(?:s|ed|ing)?\b|\bstate[- ]of[- ]the[- ]art\b"
    r"|\bknown\s+for\b|\bdesigned\s+for\b|\boptimi[sz]ed\s+for\b"
    r"|\bhigh[- ](?:quality|fidelity)\b|\bfast(?:er|est)?\b|\baccura(?:te|cy)\b"
    r"|\brobust\b|\breliabl[ey]\b|\bprecise(?:ly)?\b", re.IGNORECASE)

_FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
_HEADING = re.compile(r"^\s{0,3}#{1,6}[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$")
_RULE = re.compile(r"^\s{0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$")
_MARKER = re.compile(r"^\s*(?:[-*+]|\d{1,3}[.)])[ \t]+|^\s*>[ \t]?")
_STOP = re.compile(r"[.!?…]+[\"'”’)\]]*(?=\s)")
_CLAUSE = re.compile(r"[ \t]*;\s+|\s+[—–]\s+")
_PROSE = re.compile(r"[^\W\d_]+(?:[-'’][^\W\d_]+)*")
_CODE = re.compile(r"`[^`]*`")
_EDGE = "*_~\"'“”‘’()[]{}<>.,;:!?…|#=+"
_MARKS = "*_`|#>"
#: a stop after one of these is no sentence end ("e.g. the")
_ABBREVIATIONS = frozenset({"e.g", "eg", "i.e", "ie", "etc", "vs", "cf", "approx", "incl",
                            "ca", "no", "nr", "fig", "resp", "esp", "min", "max", "avg"})


def plain(text: str) -> str:
    """Text as a line is compared with a report: lowercase, markdown marks and
    table pipes gone, spacing collapsed."""
    flat = re.sub(r"[*_`|#>]+", " ", str(text or "").lower())
    return re.sub(r"\s+", " ", flat).strip()


def _slug(title: str) -> str:
    """The id okuro's web UI gives a heading it renders (``slugify`` in
    web/frontend/src/components/ui/markdown-content.tsx, mirrored rule for
    rule: lowercase, trim, drop all but ASCII word characters, spaces and
    hyphens, spaces to one hyphen, no hyphen at either end)."""
    low = re.sub(r"[^A-Za-z0-9_\s-]", "", title.lower().strip())
    return re.sub(r"-+", "-", re.sub(r"\s+", "-", low)).strip("-")


def _title(raw: str) -> str:
    """A heading as the reader sees it (its emphasis and code marks dropped)."""
    return re.sub(r"[*`]", "", raw).strip()


def _scan(body: str) -> tuple[list[tuple[int, int, int]], list[tuple[int, str, str]]]:
    """``(runs, heads)``: every prose run as ``(start, end, head index)`` in
    ``body`` (head index -1 = before the first heading), and every heading
    as ``(offset, section, anchor)``."""
    runs: list[tuple[int, int, int]] = []
    heads: list[tuple[int, str, str]] = []
    fence: Optional[str] = None
    run: Optional[list[int]] = None
    pos = 0

    def close():
        nonlocal run
        if run is not None and run[1] > run[0]:
            runs.append((run[0], run[1], len(heads) - 1))
        run = None

    for raw in body.splitlines(keepends=True):
        start = pos
        pos += len(raw)
        line = raw.rstrip("\r\n")
        end = start + len(line)
        if fence is not None:
            if line.strip().startswith(fence):
                fence = None
            continue
        f = _FENCE.match(line)
        if f:
            close()
            fence = f.group(1)[0] * 3
            continue
        if not line.strip() or _RULE.match(line):
            close()
            continue
        h = _HEADING.match(line)
        if h:
            close()
            title = _title(h.group(1))
            heads.append((start, title, _slug(title)))
            continue
        stripped = line.strip()
        if stripped.startswith("|"):
            close()
            if set(stripped) <= set("|-: \t"):
                continue                                     # the table's rule row
            cell = start + line.index("|") + 1
            for piece in line[line.index("|") + 1:].split("|"):
                runs.append((cell, cell + len(piece), len(heads) - 1))
                cell += len(piece) + 1
            continue
        m = _MARKER.match(line)
        if m:
            close()
            run = [start + m.end(), end]
            continue
        if run is not None:
            run[1] = end                                     # a wrapped line
        else:
            run = [start + len(line) - len(line.lstrip()), end]
    close()
    return runs, heads


def _trim(body: str, a: int, b: int) -> tuple[int, int]:
    while a < b and body[a].isspace():
        a += 1
    while b > a and body[b - 1].isspace():
        b -= 1
    return a, b


def _ends(text: str) -> Iterator[int]:
    """Where each sentence of a run ends (offsets into ``text``)."""
    for m in _STOP.finditer(text):
        before = text[:m.start()].rsplit(None, 1)
        word = before[-1].lower().lstrip("([\"'“‘") if before else ""
        if word in _ABBREVIATIONS or (len(word) == 1 and word.isalpha()):
            continue
        after = text[m.end():].lstrip()
        if after[:1].islower():
            continue
        yield m.end()


def _pieces(body: str, a: int, b: int) -> Iterator[tuple[int, int]]:
    """The sentences of the run ``body[a:b]`` — a long one by its clauses."""
    text = body[a:b]
    cut = 0
    for end in [*_ends(text), len(text)]:
        s, e = _trim(body, a + cut, a + end)
        cut = end
        if e <= s:
            continue
        if e - s <= LINE_MAX:
            yield s, e
            continue
        part = s
        for m in _CLAUSE.finditer(body, s, e):
            yield _trim(body, part, m.start())
            part = m.end()
        yield _trim(body, part, e)


def _words(text: str) -> int:
    """The words of letters in ``text`` outside its code spans."""
    return sum(1 for tok in _CODE.sub(" ", text).split() if _PROSE.fullmatch(tok.strip(_EDGE)))


def _quotable(text: str) -> bool:
    return 0 < len(text) <= LINE_MAX and _words(text) >= MIN_WORDS


def sentences(body: str) -> list[dict]:
    """Every quotable sentence of the report, in report order, each once:
    ``[{text, section, anchor}]`` — ``text`` is ``body[start:end]``;
    ``section`` / ``anchor`` the heading it stands under (None before the
    first heading)."""
    body = str(body or "")
    runs, heads = _scan(body)
    out, seen = [], set()
    for a, b, head in runs:
        for s, e in _pieces(body, a, b):
            text = body[s:e]
            if text in seen or not _quotable(text):
                continue
            seen.add(text)
            _, section, anchor = heads[head] if head >= 0 else (0, None, None)
            out.append({"text": text, "section": section, "anchor": anchor})
    return out


def candidates(body: str) -> list[dict]:
    """The report's sentences that name a strength (:data:`STRENGTH`); when
    none does, every sentence — the owner picks."""
    every = sentences(body)
    return [c for c in every if STRENGTH.search(c["text"])] or every


def _plain_map(body: str) -> tuple[str, list[int]]:
    """:func:`plain` of ``body`` with, for each of its characters, the
    offset in ``body`` it came from."""
    chars: list[str] = []
    where: list[int] = []
    space = True
    for i, ch in enumerate(body):
        if ch in _MARKS or ch.isspace():
            if not space:
                chars.append(" ")
                where.append(i)
                space = True
            continue
        for low in ch.lower():
            chars.append(low)
            where.append(i)
        space = False
    if chars and chars[-1] == " ":
        chars.pop()
        where.pop()
    return "".join(chars), where


def _spots(body: str, text: str) -> list[int]:
    """Offsets where ``text`` stands in ``body``: exact first, else ignoring
    case, spacing and markdown marks."""
    text = str(text or "").strip()
    if not text:
        return []
    out, i = [], body.find(text)
    while i >= 0:
        out.append(i)
        i = body.find(text, i + 1)
    if out:
        return out
    flat, where = _plain_map(body)
    needle = plain(text)
    i = flat.find(needle) if needle else -1
    while i >= 0:
        out.append(where[i])
        i = flat.find(needle, i + 1)
    return out


def place(body: str, text: str, *, anchor: Optional[str] = None) -> dict:
    """``{section, anchor}`` of the heading ``text`` stands under in the
    report: its first place, or the place under ``anchor`` when it stands
    there too. ``{None, None}`` when it stands nowhere (or before any
    heading)."""
    body = str(body or "")
    _, heads = _scan(body)
    placed = []
    for at in _spots(body, text):
        above = [h for h in heads if h[0] <= at]
        placed.append({"section": above[-1][1], "anchor": above[-1][2]} if above
                      else {"section": None, "anchor": None})
    for p in placed:
        if anchor and p["anchor"] == anchor:
            return p
    return placed[0] if placed else {"section": None, "anchor": None}


__all__ = ["LINE_MAX", "MIN_WORDS", "STRENGTH", "candidates", "place", "plain", "sentences"]
