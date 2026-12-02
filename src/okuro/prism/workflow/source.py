# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro·prism workflow — the SOURCE BODY, located. Finds where each
#   understood section sits in the artifact text (from the verbatim anchor the
#   understand node emits, else the source's own heading) and turns any quote a
#   model returns into the exact source substring behind it, or nothing. The one
#   owner of "where is this in the document", so gather's material view and
#   evidence verification cannot drift apart.
# index: SourceText | SourceText.quote | SourceText.section_spans | MIN_QUOTE_CHARS
# AGENT_HEADER_END -->
"""The artifact body, addressable by section and by quote.

The understand node reads the whole document and returns SECTIONS with gists.
A gist is a paraphrase: fine for choosing topics, wrong as material — gather fed
it to the model, so every "verbatim" evidence span was a rewrite of a rewrite
(4.9 % of spans traced to the source on the 2026-09-21 rack-NAS run) and the
6x12 ranked table never reached a slide.

This module gives every node the text itself:

* ``section_spans`` finds each section in the body — by the verbatim opening
  words understand now emits (``Section.anchor``), else by matching the source's
  own markdown heading. Spans are computed on read, never stored, so a cached
  understanding keeps working and a changed body cannot serve stale offsets.
* ``quote`` returns the exact source substring a model's quote refers to. The
  comparison ignores case, whitespace runs, markdown emphasis/table markup and
  typographic dashes/quotes — nothing else. What comes back is always a literal
  slice of the body, so "verbatim" is true by construction; a quote that is not
  in the source comes back empty rather than being passed off as one. A quote
  that MISSES by one modifier, or that is a short complete line, is recovered to
  the literal slice behind it rather than thrown away — measured, both ways a
  quote missed across 771 stored facts were recoverable, and each miss refused a
  whole strict build two nodes later.
* ``tables`` parses the document's markdown TABLES in code (P1.8): header and
  every row, every cell, verbatim. A table is structured data the source already
  typed, so reading it through a model can only lose cells — the 6x12 ranked
  table came back as one-row facts cut to three columns.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from dataclasses import dataclass
from typing import Optional, Sequence

#: A quote shorter than this (after folding) proves nothing — "the" is in every
#: document. Same floor gather has always used for its grounding count. ONE
#: exemption: a short quote that is a complete, unique LINE of the source names
#: a place rather than being a scrap of one (``SourceText.quote`` pass 3).
MIN_QUOTE_CHARS = 12

# Markup that changes the bytes but not the words. Emphasis markers vanish
# (``**RS-409**`` reads as ``RS-409``); structural markers become a space
# (``| 100 | ZH |`` reads as ``100 ZH``).
_DROP = frozenset("*`_")
_SPACE = frozenset("|#>")
_FOLD = {
    "—": "-", "–": "-", "−": "-", "‐": "-", "‑": "-",
    "‘": "'", "’": "'", "“": '"', "”": '"', " ": " ",
    "→": "->",
}
_ELLIPSIS = re.compile(r"\.\.\.|…")
_HEADING = re.compile(r"^#{1,6}[ \t]+(.+?)[ \t#]*$", re.MULTILINE)
_LIST_MARK = re.compile(r"^[ \t>]*(?:[-*+]|\d{1,3}[.)])?[ \t*_`]*$")


def _fold(text: str) -> tuple[str, list[int]]:
    """``text`` folded for comparison, plus each folded char's index in ``text``."""
    out: list[str] = []
    idx: list[int] = []
    space = True                      # swallow leading whitespace
    for i, ch in enumerate(text or ""):
        if ch in _DROP:
            continue
        if ch in _SPACE:
            ch = " "
        rep = _FOLD.get(ch, ch)
        for c in rep:
            if c.isspace():
                if space:
                    continue
                out.append(" ")
                idx.append(i)
                space = True
            else:
                out.append(c.lower())
                idx.append(i)
                space = False
    while out and out[-1] == " ":
        out.pop()
        idx.pop()
    return "".join(out), idx


def fold(text: str) -> str:
    """The comparison form of ``text`` (see module docstring)."""
    return _fold(text)[0]


# ── markdown tables ──────────────────────────────────────────────────────────
_PIPE = re.compile(r"(?<!\\)\|")
_DELIM_CELL = re.compile(r"^:?-+:?$")
#: Bold and code markers are markup, not value: ``**RS-409**`` is the value
#: ``RS-409``. A single ``*`` stays — "CHF-yr*" carries a footnote mark.
_CELL_MARKUP = re.compile(r"\*\*|__|`")


@dataclass(frozen=True)
class SourceTable:
    """One markdown table of the source, parsed in code.

    ``columns`` and every row cell are the source's own text with only bold/code
    markers removed; each row has exactly one cell per column. ``header_line`` is
    the literal header row — a slice of the body, usable as a verbatim quote.
    """

    start: int
    end: int
    header_line: str
    columns: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]


def _split_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    return [c.strip().replace("\\|", "|") for c in _PIPE.split(s)]


def _clean_cell(cell: str) -> str:
    return _CELL_MARKUP.sub("", cell).strip()


def _is_delimiter(line: str) -> bool:
    cells = _split_row(line)
    return bool(cells) and "-" in line and all(_DELIM_CELL.match(c) for c in cells)


def parse_tables(body: str) -> list[SourceTable]:
    """Every GFM pipe table in ``body``, in document order.

    A table is a header row, a delimiter row with as many cells, and the rows
    below it up to the first blank or pipe-less line. A row with fewer cells is
    padded with "" (GFM renders those cells empty); a row with MORE cells than the
    header keeps them, joined into its last cell, so no cell is lost to parsing.
    """
    out: list[SourceTable] = []
    lines = (body or "").splitlines(keepends=True)
    offsets: list[int] = []
    pos = 0
    for ln in lines:
        offsets.append(pos)
        pos += len(ln)
    i = 0
    while i + 1 < len(lines):
        head, delim = lines[i], lines[i + 1]
        if "|" not in head or not _is_delimiter(delim) \
                or len(_split_row(head)) != len(_split_row(delim)):
            i += 1
            continue
        columns = tuple(_clean_cell(c) for c in _split_row(head))
        width = len(columns)
        rows: list[tuple[str, ...]] = []
        j = i + 2
        while j < len(lines) and lines[j].strip() and "|" in lines[j]:
            cells = [_clean_cell(c) for c in _split_row(lines[j])]
            if len(cells) > width:
                cells = cells[:width - 1] + [" | ".join(cells[width - 1:])]
            rows.append(tuple(cells + [""] * (width - len(cells))))
            j += 1
        end = offsets[j - 1] + len(lines[j - 1].rstrip("\n"))
        out.append(SourceTable(start=offsets[i], end=end,
                               header_line=head.strip(), columns=columns,
                               rows=tuple(rows)))
        i = j
    return out


class SourceText:
    """One artifact body, folded once, queried many times."""

    def __init__(self, body: str):
        self.body = body or ""
        self._folded, self._idx = _fold(self.body)

    # ── quotes ────────────────────────────────────────────────────────────────
    def _span(self, fn: str, start: int = 0) -> Optional[tuple[int, int]]:
        """``[start, end)`` of an ALREADY FOLDED needle, or None."""
        k = self._folded.find(fn, bisect_left(self._idx, start))
        if k < 0:
            return None
        return self._idx[k], self._idx[k + len(fn) - 1] + 1

    def find(self, needle: str, start: int = 0) -> Optional[tuple[int, int]]:
        """``[start, end)`` of ``needle`` in the body, compared folded, searching
        from body offset ``start``. None when absent or too short to prove anything."""
        fn = fold(needle)
        if len(fn) < MIN_QUOTE_CHARS:
            return None
        return self._span(fn, start)

    @property
    def _lines(self) -> dict[str, tuple[int, int]]:
        """``{folded line text: (start, end)}`` for every line whose folded text is
        UNIQUE in the body. A line that folds like another is absent: it no longer
        identifies a place, which is the only thing a short quote can prove."""
        if not hasattr(self, "_line_index"):
            index: dict[str, tuple[int, int]] = {}
            dupes: set[str] = set()
            pos = 0
            for ln in self.body.splitlines(keepends=True):
                text = ln.rstrip("\n")
                key = fold(text)
                if key:
                    if key in index:
                        dupes.add(key)
                    else:
                        index[key] = (pos, pos + len(text))
                pos += len(ln)
            self._line_index = {k: v for k, v in index.items() if k not in dupes}
        return self._line_index

    def _longest_run(self, fn: str) -> Optional[tuple[int, int]]:
        """The span of the LONGEST contiguous word-run of a folded quote that is in
        the body and still clears the floor, or None.

        A model that drops, moves or adds one modifier inside an otherwise copied
        quote (measured: ``~150-200W -> 395-525 CHF/yr`` against the source's
        ``150-200W -> ~395-525 CHF/yr``) has still pointed at a real place. What
        comes back is a literal slice of that place, never the model's wording —
        the shortened quote, not a repaired one.
        """
        words = fn.split(" ")
        if len(words) < 2:
            return None
        runs = {" ".join(words[i:j])
                for i in range(len(words)) for j in range(i + 1, len(words) + 1)}
        for run in sorted(runs, key=len, reverse=True):
            if len(run) < MIN_QUOTE_CHARS:
                break                      # sorted: everything after is shorter
            span = self._span(run)
            if span is not None:
                return span
        return None

    def quote(self, text: str) -> str:
        """The exact source substring ``text`` quotes, or "" when it is not in the
        source.

        Four passes, each returning a literal slice — never the model's wording:

        1. the whole quote, folded;
        2. a quote the model shortened with an ellipsis: its longest verbatim piece;
        3. a quote under the floor that IS a complete, unique line of the source —
           a heading or a table header the model copied to point at a structure
           (measured: ``## Avoid list``). The floor rejects a scrap that proves
           nothing; a whole line names a place;
        4. the longest verbatim word-run of the quote (see :meth:`_longest_run`).
        """
        span = self.find(text)
        if span is None and _ELLIPSIS.search(text or ""):
            for piece in sorted(_ELLIPSIS.split(text), key=len, reverse=True):
                span = self.find(piece)
                if span is not None:
                    break
        fn = fold(text)
        if span is None and fn:
            span = self._lines.get(fn) or self._longest_run(fn)
        if span is None:
            return ""
        return self.body[span[0]:span[1]].strip()

    # ── sections ──────────────────────────────────────────────────────────────
    def _heading_start(self, heading: str, cursor: int) -> Optional[int]:
        """Start of the source heading line that names this section, at/after
        ``cursor``. Either may contain the other ("Ranked candidates" vs the
        understood "Ranked candidates table")."""
        want = fold(heading)
        if not want:
            return None
        for m in _HEADING.finditer(self.body, cursor):
            have = fold(m.group(1))
            if have and (have in want or want in have):
                return m.start()
        return None

    def _own_start(self, pos: int, floor: int) -> int:
        """Widen a located start to what belongs to the section: the markup that
        opens its line (``| # |`` of a table, ``**`` of a bold lead), and the
        heading line right above it — otherwise the heading would trail at the
        end of the PREVIOUS section. Never earlier than ``floor``."""
        line = self.body.rfind("\n", 0, pos) + 1
        if line >= floor and (not fold(self.body[line:pos])
                              or _LIST_MARK.match(self.body[line:pos])):
            pos = line
        prev_end = pos - 1
        while prev_end > floor and self.body[prev_end - 1] in " \t\n":
            prev_end -= 1
        prev_line = self.body.rfind("\n", 0, prev_end) + 1
        if prev_line >= floor and _HEADING.match(self.body, prev_line) \
                and _HEADING.match(self.body, prev_line).end() >= prev_end:
            pos = prev_line
        return pos

    def section_spans(self, sections: Sequence) -> dict[str, tuple[int, int]]:
        """``{section_id: (start, end)}`` for every section found in the body.

        Sections are located in document order: each by its verbatim ``anchor``,
        else by its heading, searching forward from the previous section's start.
        A section runs to the next LOCATED section's start (or the end of the
        body). A section found neither way is absent from the result — the caller
        decides what an unlocated section means; it is never guessed.
        """
        starts: list[tuple[str, int]] = []
        cursor = 0
        for s in sections:
            pos: Optional[int] = None
            anchor = getattr(s, "anchor", "") or ""
            if anchor:
                span = self.find(anchor, cursor)
                pos = span[0] if span else None
            if pos is None:
                pos = self._heading_start(getattr(s, "heading", "") or "", cursor)
            if pos is not None:
                pos = self._own_start(pos, starts[-1][1] + 1 if starts else 0)
                starts.append((s.id, pos))
                cursor = pos + 1
        spans: dict[str, tuple[int, int]] = {}
        for i, (sid, pos) in enumerate(starts):
            end = starts[i + 1][1] if i + 1 < len(starts) else len(self.body)
            spans[sid] = (pos, end)
        return spans

    # ── tables ────────────────────────────────────────────────────────────────
    @property
    def tables(self) -> list[SourceTable]:
        """Every markdown table of the body (parsed once)."""
        if not hasattr(self, "_tables"):
            self._tables = parse_tables(self.body)
        return self._tables

    def tables_within(self, spans: Sequence[tuple[int, int]]) -> list[SourceTable]:
        """The tables that START inside any of ``spans``, in document order."""
        return [t for t in self.tables if any(a <= t.start < b for a, b in spans)]

    def section_tables(self, sections: Sequence) -> dict[str, list[SourceTable]]:
        """``{section_id: [tables]}`` for every located section holding a table."""
        out: dict[str, list[SourceTable]] = {}
        for sid, span in self.section_spans(sections).items():
            found = self.tables_within([span])
            if found:
                out[sid] = found
        return out


__all__ = ["MIN_QUOTE_CHARS", "SourceTable", "SourceText", "fold", "parse_tables"]
