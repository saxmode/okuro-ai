# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Deterministic text metrics for Profile v2 — one pure function per
#   check id, shared by the L1 probe (okuro measure profile-ops) and the
#   post-render checks. No model, no I/O, no randomness.
# index: text units (lines, blocks, sentence units, words) | shape metrics |
#   readability (en Flesch-Kincaid, de Wiener Sachtextformel) | term rate |
#   number atoms (locale, date, unit, scale normalisation) | anchors and positions |
#   details block / topic map | caveats, reasons, gists, charts | CHECKS
# AGENT_HEADER_END -->
"""Profile v2 metrics: what a rendered text measurably IS.

Every slider instruction in the registry names a ``check_id``; this module owns
the function behind each id (:data:`CHECKS`) and its expected direction between
the slider's poles (:data:`CHECK_SIGN`). The L1 probe asks "does the
instruction move its metric?", the post-check asks "did this render hit it?" —
both read the same numbers, so a probe verdict and a receipt cannot disagree
about what was measured.

Heuristics, stated honestly. Syllables, sentence ends, acronyms, causal and
hedging cue words and claim anchors are pattern matches, not parses. They are
stable (same text, same number) and directional (they move the way the
instruction asks), which is what a manipulation check needs. They are not a
comprehension measure and do not claim to be.

Languages: ``en`` and ``de``. Numbers are compared as VALUES: "1'250.50",
"1.250,50", "1,250.50" and "CHF 1250.5" are one atom; "29.10.2026",
"29. Oktober 2026", "29 October 2026" and "2026-10-29" are one date; "138k"
and "138,000" are one number.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Iterable, Mapping, Optional

# ── text units ──────────────────────────────────────────────────────────

# A numbered item is "1. text", never a German date "1. Dezember".
_NOT_MONTH = (r"(?!(?:jan|feb|mär|maer|apr|mai|jun|jul|aug|sep|okt|nov|dez)[a-zä]*\b)")
_BULLET = re.compile(rf"(?i)^\s*(?:[-*•–·▪◦]\s+|\d{{1,2}}[.)]\s+{_NOT_MONTH})\S")
_TABLE = re.compile(r"^\s*\|.*\|\s*$")
_TABLE_RULE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")
_HEADING = re.compile(r"^\s*(?:#{1,6}\s+\S|\*\*[^*\n]{1,80}\*\*:?\s*$|__[^_\n]{1,80}__:?\s*$)")
_WORD = re.compile(r"[0-9A-Za-zÀ-ÖØ-öø-ÿ][0-9A-Za-zÀ-ÖØ-öø-ÿ'’.,\-]*")

# Abbreviations whose dot does not end a sentence (lower-cased, dot kept).
_ABBREV = frozenset({
    "e.g.", "i.e.", "etc.", "vs.", "approx.", "no.", "dr.", "mr.", "ms.", "fig.",
    "z.b.", "d.h.", "u.a.", "ca.", "bzw.", "usw.", "nr.", "inkl.", "evtl.",
    "ggf.", "fr.", "rp.", "sog.", "vgl.", "bspw.", "mio.", "mrd.", "tsd.", "jan.", "feb.",
    "mär.", "apr.", "jun.", "jul.", "aug.", "sep.", "sept.", "okt.", "oct.", "nov.", "dez.",
    "dec.", "st.",
})
#: Spaced two-token abbreviations ("z. B."), checked on the last two tokens.
_ABBREV2 = frozenset({"z. b.", "d. h.", "u. a.", "z. t.", "o. ä."})


def lines(text: str) -> list[str]:
    """Non-empty lines, stripped of trailing space."""
    return [ln.rstrip() for ln in (text or "").splitlines() if ln.strip()]


def blocks(text: str) -> list[list[str]]:
    """Paragraph blocks: runs of non-empty lines separated by blank lines."""
    out: list[list[str]] = []
    cur: list[str] = []
    for ln in (text or "").splitlines():
        if ln.strip():
            cur.append(ln.rstrip())
        elif cur:
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    return out


def is_bullet(line: str) -> bool:
    return bool(_BULLET.match(line))


def is_table(line: str) -> bool:
    return bool(_TABLE.match(line) or _TABLE_RULE.match(line))


def is_heading(line: str) -> bool:
    return bool(_HEADING.match(line)) and not is_bullet(line)


def _strip_markup(line: str) -> str:
    s = re.sub(rf"(?i)^\s*(?:#{{1,6}}\s+|[-*•–·▪◦]\s+|\d{{1,2}}[.)]\s+{_NOT_MONTH}|>\s*)", "", line)
    return s.replace("**", "").replace("__", "").replace("`", "").strip()


def word_list(text: str) -> list[str]:
    """Word tokens. Numbers count as words; markup and punctuation do not."""
    out = []
    for ln in lines(text):
        if _TABLE_RULE.match(ln):
            continue
        for w in _WORD.findall(_strip_markup(ln).replace("|", " ")):
            w = w.rstrip(".,'’-")
            if w:
                out.append(w)
    return out


def words(text: str) -> int:
    return len(word_list(text))


def _split_prose(s: str) -> list[str]:
    """Split one prose line at sentence ends, keeping abbreviations, decimals,
    dates ("29.10.2026") and German ordinals ("1. Dezember") together."""
    out: list[str] = []
    start = 0
    for m in re.finditer(r"[.!?…]+[\"'”’)]*(?=\s+|$)", s):
        end = m.end()
        before = s[start:m.start() + 1]
        toks = before.lower().split()
        last = toks[-1] if toks else ""
        if last in _ABBREV or " ".join(toks[-2:]) in _ABBREV2 or last in ("z.", "d.", "u.", "o."):
            continue
        if re.fullmatch(r"\(?\d{1,2}\.", last):          # ordinal day: "1. Dezember"
            rest = s[end:].lstrip()
            if rest[:1].isupper() or rest[:1].isdigit():
                nxt = rest.split()[0] if rest.split() else ""
                if re.match(r"(?i)(jan|feb|mär|maer|apr|mai|jun|jul|aug|sep|okt|nov|dez)", nxt):
                    continue
        piece = s[start:end].strip()
        if piece:
            out.append(piece)
        start = end
    tail = s[start:].strip()
    if tail:
        out.append(tail)
    return out


def sentence_units(text: str, *, headings: bool = False) -> list[str]:
    """Sentence units in reading order. A bullet line or a table row is ONE
    unit; prose lines are split at sentence ends. Headings are units only when
    asked (positions want them, words-per-sentence does not)."""
    units: list[str] = []
    for ln in lines(text):
        if _TABLE_RULE.match(ln):
            continue
        if is_heading(ln):
            if headings:
                units.append(_strip_markup(ln))
            continue
        if is_bullet(ln) or is_table(ln):
            body = _strip_markup(ln).replace("|", " ").strip()
            if body:
                units.append(body)
            continue
        units.extend(_split_prose(_strip_markup(ln)))
    return [u for u in units if _WORD.search(u)]


# ── shape ───────────────────────────────────────────────────────────────

def words_per_sentence(text: str) -> float:
    units = sentence_units(text)
    if not units:
        return 0.0
    return round(sum(len(word_list(u)) for u in units) / len(units), 2)


def bullet_ratio(text: str) -> float:
    """Bullet or table lines ÷ non-empty lines."""
    ls = lines(text)
    if not ls:
        return 0.0
    return round(sum(1 for ln in ls if is_bullet(ln) or is_table(ln)) / len(ls), 3)


def headings(text: str) -> int:
    return sum(1 for ln in lines(text) if is_heading(ln))


def paragraphs(text: str) -> int:
    return len(blocks(text))


def table_rows(text: str) -> int:
    return sum(1 for ln in lines(text) if _TABLE.match(ln) and not _TABLE_RULE.match(ln))


# ── readability ─────────────────────────────────────────────────────────

_VOWELS = {"en": "aeiouy", "de": "aeiouyäöü"}


def syllables(word: str, lang: str = "en") -> int:
    """Vowel-group count; English drops a silent final e. Minimum 1."""
    w = re.sub(r"[^a-zäöüß]", "", word.lower())
    if not w:
        return 0
    groups = re.findall(f"[{_VOWELS.get(lang, _VOWELS['en'])}]+", w)
    n = len(groups)
    if lang == "en" and w.endswith("e") and not w.endswith(("le", "ee")) and n > 1:
        n -= 1
    return max(1, n)


def readability_grade(text: str, lang: str = "en") -> float:
    """School-grade readability. ``en``: Flesch-Kincaid grade level. ``de``:
    1st Wiener Sachtextformel (Bamberger & Vanecek), also a school grade.
    Number tokens are not words for this purpose."""
    units = sentence_units(text)
    ws = [w for w in word_list(text) if re.search(r"[A-Za-zÀ-ÿ]", w)]
    if not units or not ws:
        return 0.0
    n = len(ws)
    sl = n / len(units)
    syl = [syllables(w, lang) for w in ws]
    if lang == "de":
        ms = 100 * sum(1 for s in syl if s >= 3) / n
        iw = 100 * sum(1 for w in ws if len(w) > 6) / n
        es = 100 * sum(1 for s in syl if s == 1) / n
        return round(0.1935 * ms + 0.1672 * sl + 0.1297 * iw - 0.0327 * es - 0.875, 2)
    return round(0.39 * sl + 11.8 * (sum(syl) / n) - 15.59, 2)


# ── terms ───────────────────────────────────────────────────────────────

_ACRONYM = re.compile(r"\b[A-ZÄÖÜ][A-ZÄÖÜ0-9]{1,7}s?\b")
#: Upper-case tokens that are not field jargon: currencies and units a lay
#: reader meets daily, and pronouns/shouting.
_NOT_JARGON = frozenset({
    "USD", "CHF", "EUR", "GBP", "OK", "AM", "PM", "TV", "I", "A", "CEST", "CET",
    "KG", "KM", "CM", "MM", "UND", "DIE", "DER", "DAS",
})


def acronyms(text: str) -> list[str]:
    out = []
    for w in _ACRONYM.findall(" ".join(_strip_markup(ln) for ln in lines(text))):
        base = w[:-1] if w.endswith("s") and w[:-1].isupper() else w
        if base not in _NOT_JARGON and not base.isdigit():
            out.append(base)
    return out


def term_rate(text: str, lexicon: Iterable[str] = ()) -> float:
    """Jargon hits per 100 words: acronyms plus the given field terms
    (case-insensitive, whole-word)."""
    n = words(text)
    if not n:
        return 0.0
    hits = len(acronyms(text))
    flat = " ".join(_strip_markup(ln) for ln in lines(text))
    for term in lexicon:
        hits += len(re.findall(rf"(?i)(?<!\w){re.escape(term)}(?!\w)", flat))
    return round(100 * hits / n, 2)


# ── numbers ─────────────────────────────────────────────────────────────

_MONTHS = {
    "jan": 1, "january": 1, "januar": 1, "jän": 1, "jänner": 1,
    "feb": 2, "february": 2, "februar": 2,
    "mar": 3, "march": 3, "mär": 3, "märz": 3, "maerz": 3,
    "apr": 4, "april": 4,
    "may": 5, "mai": 5,
    "jun": 6, "june": 6, "juni": 6,
    "jul": 7, "july": 7, "juli": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "okt": 10, "oktober": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12, "dez": 12, "dezember": 12,
}
_MONTH_RE = "|".join(sorted((re.escape(k) for k in _MONTHS), key=len, reverse=True))

_DATE_PATTERNS = [
    # 2026-10-29
    (re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b"), ("y", "m", "d")),
    # 29.10.2026 · 29/10/2026 · 29.10.26
    (re.compile(r"\b(\d{1,2})[./](\d{1,2})[./](\d{4}|\d{2})\b"), ("d", "m", "y")),
    # 29. Oktober 2026 · 29 October 2026 · 1st December
    (re.compile(rf"(?i)\b(\d{{1,2}})(?:st|nd|rd|th|\.)?\s+({_MONTH_RE})\.?(?:,?\s+(\d{{4}}))?\b"),
     ("d", "mon", "y")),
    # October 29, 2026 · December 1
    (re.compile(rf"(?i)\b({_MONTH_RE})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?\b(?:,?\s+(\d{{4}}))?"),
     ("mon", "d", "y")),
]
# German day.month. without a year ("bis 15.11."). German only: in English
# "rose 1.5." is a decimal at a sentence end.
_DATE_DE_DM = re.compile(r"(?<![\d.,])(\d{1,2})\.(\d{1,2})\.(?!\d)")

_NUM = re.compile(
    r"(?<![\w.,'’])"
    r"(\d{1,3}(?:(?:[’'  ]|,(?=\d{3}(?!\d))|\.(?=\d{3}(?!\d)))\d{3})+(?:[.,]\d+)?"
    r"|\d+(?:[.,]\d+)?)"
    r"(?:\s?(k|K|Tsd\.?|Mio\.?|Mrd\.?|million|millions|billion|Millionen|Milliarden|M)(?![\w]))?"
)
_SCALE = {"k": 1_000, "tsd": 1_000, "m": 1_000_000, "mio": 1_000_000, "million": 1_000_000,
          "millions": 1_000_000, "millionen": 1_000_000, "billion": 1_000_000_000,
          "mrd": 1_000_000_000, "milliarden": 1_000_000_000}


# Which mark groups thousands when it stands alone before exactly three
# digits: a comma in English ("1,250" = 1250), a dot in German and its
# neighbours ("1.250" = 1250). Elsewhere the lone mark is the decimal point.
_COMMA_GROUP_LANGS = frozenset({"en"})
_DOT_GROUP_LANGS = frozenset({"de", "it", "es", "pt", "nl"})


def _to_value(raw: str, lang: str) -> Optional[Decimal]:
    """One number token → its value. Grouping: apostrophes and spaces always;
    a comma or dot followed by exactly three digits is a group mark when the
    other mark is the decimal or, alone, by the text's language (en ``1,250``
    = 1250, de ``1.250`` = 1250). Otherwise the mark is the decimal point.
    ``lang`` is THIS text's language — a source and its translation are each
    parsed in their own (``out_lang`` on the two-sided metrics)."""
    s = re.sub(r"[’'  ]", "", raw)
    if "," in s and "." in s:
        dec = "," if s.rfind(",") > s.rfind(".") else "."
        grp = "." if dec == "," else ","
        s = s.replace(grp, "").replace(dec, ".")
    elif "," in s:
        parts = s.split(",")
        if len(parts) > 2 or (len(parts[-1]) == 3 and lang in _COMMA_GROUP_LANGS):
            s = s.replace(",", "")
        else:
            s = s.replace(",", ".")
    elif "." in s:
        parts = s.split(".")
        if len(parts) > 2 or (len(parts[-1]) == 3 and lang in _DOT_GROUP_LANGS):
            s = s.replace(".", "")
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def _fmt(v: Decimal) -> str:
    v = v.normalize()
    q = format(v, "f")
    return q.rstrip("0").rstrip(".") if "." in q else q


def number_atoms(text: str, lang: str = "en") -> dict[str, set]:
    """``{"dates": {(y|None, m, d)}, "numbers": {canonical value strings}}``.

    Dates are taken first and their spans removed, so "29.10.2026" is one date,
    not the numbers 29.1 and 2026. Forms: ISO, d.m.y / d/m/y, "29. Oktober
    2026", "29 October", "October 29, 2026", "15 Nov", and in German "15.11.".
    A date with a year and the same day and month without one match in
    :func:`number_retention` and :func:`new_numbers`."""
    flat = " ".join(_strip_markup(ln) for ln in lines(text)) if text else ""
    dates: set = set()
    spans: list[tuple[int, int]] = []
    patterns = list(_DATE_PATTERNS)
    if lang == "de":
        patterns.append((_DATE_DE_DM, ("d", "m")))
    for pat, order in patterns:
        for m in pat.finditer(flat):
            if any(s <= m.start() < e for s, e in spans):
                continue
            parts = dict(zip(order, m.groups()))
            if (parts.get("mon") or "") == "may":   # the modal verb, not the month
                continue
            try:
                d = int(parts["d"])
                mon = parts.get("m")
                month = int(mon) if mon else _MONTHS[parts["mon"].lower().rstrip(".")]
                y = parts.get("y")
                year = (int(y) + (2000 if len(y) == 2 else 0)) if y else None
            except (KeyError, ValueError, TypeError):
                continue
            if 1 <= d <= 31 and 1 <= month <= 12:
                dates.add((year, month, d))
                spans.append(m.span())
    masked = list(flat)
    for s, e in spans:
        masked[s:e] = " " * (e - s)
    flat = "".join(masked)
    numbers: set = set()
    for m in _NUM.finditer(flat):
        v = _to_value(m.group(1), lang)
        if v is None:
            continue
        scale = (m.group(2) or "").lower().rstrip(".")
        if scale:
            v = v * _SCALE.get(scale, 1)
        numbers.add(_fmt(v))
    return {"dates": dates, "numbers": numbers}


def _date_kept(d: tuple, out_dates: set) -> bool:
    """Same day and month; a year on only one side does not break the match
    ("15. November" keeps "15.11.2026")."""
    y, m, day = d
    return any(o[1:] == (m, day) and (o[0] == y or None in (o[0], y)) for o in out_dates)


def number_retention(source: str, output: str, lang: str = "en", *,
                     out_lang: Optional[str] = None) -> float:
    """Share of the source's number and date atoms found in the output (1.0 when
    the source has none). The probe's guarantee check; target = 1.0.

    ``lang`` is the SOURCE's language, ``out_lang`` the output's (default: the
    same). Each side is parsed in its own: an English "1,250" rendered in
    German as "1.250" is the same value, and a German "1,250" is 1.25."""
    src, out = number_atoms(source, lang), number_atoms(output, out_lang or lang)
    total = len(src["numbers"]) + len(src["dates"])
    if not total:
        return 1.0
    kept = len(src["numbers"] & out["numbers"])
    # A year-less source date written with its year still counts; the date's
    # year then appears as a number in the output and is not "new".
    kept += sum(1 for d in src["dates"] if _date_kept(d, out["dates"]))
    return round(kept / total, 3)


def missing_numbers(source: str, output: str, lang: str = "en", *,
                    out_lang: Optional[str] = None) -> list[str]:
    src, out = number_atoms(source, lang), number_atoms(output, out_lang or lang)
    miss = sorted(src["numbers"] - out["numbers"], key=lambda s: (len(s), s))
    miss += [f"{d[0] or '????'}-{d[1]:02d}-{d[2]:02d}" for d in sorted(
        src["dates"], key=lambda t: (t[0] or 0, t[1], t[2])) if not _date_kept(d, out["dates"])]
    return miss


_LABEL = re.compile(
    r"(?i)\b(option|variant|variante|alternative|step|schritt|phase|stage|stufe|scenario|"
    r"szenario|part|teil|path|weg|pfad|point|punkt|item)\s+(\d{1,2})\b(?![.,]\d)")


def new_numbers(source: str, output: str, lang: str = "en", *,
                ignore_gists: bool = True, out_lang: Optional[str] = None) -> list[str]:
    """Number atoms in the output that the source does not contain — an
    invented figure, or a computed one the sender never stated. Gist phrases
    the Numbers slider asks for ("about 1 in 8") are ignored by default."""
    if ignore_gists:
        output = _GIST.sub(" ", output or "")
    # Labels the render numbers itself ("Option 2", "Schritt 3") are not
    # figures — unless the source carries that very label.
    output = _LABEL.sub(lambda m: m.group(0) if re.search(
        rf"(?i)\b{re.escape(m.group(1))}\s+{m.group(2)}\b", source or "") else m.group(1),
        output or "")
    src, out = number_atoms(source, lang), number_atoms(output, out_lang or lang)
    # A source date's year may surface on its own ("in 2026") — not new.
    allowed = src["numbers"] | {str(d[0]) for d in src["dates"] if d[0]}
    new = sorted(out["numbers"] - allowed, key=lambda s: (len(s), s))
    new += [f"{d[0] or '????'}-{d[1]:02d}-{d[2]:02d}" for d in sorted(
        out["dates"], key=lambda t: (t[0] or 0, t[1], t[2]))
        if not any(sd[1:] == d[1:] and (sd[0] == d[0] or None in (sd[0], d[0]))
                   for sd in src["dates"])]
    return new


# ── anchors and positions ───────────────────────────────────────────────

def find_unit(text: str, pattern: str) -> Optional[int]:
    """Index of the first sentence unit (headings included) matching
    ``pattern`` (a case-insensitive regex), or None."""
    rx = re.compile(pattern, re.IGNORECASE)
    for i, u in enumerate(sentence_units(text, headings=True)):
        if rx.search(u):
            return i
    return None


def position(text: str, pattern: str) -> Optional[float]:
    """Relative position 0.0 (first unit) … 1.0 (last unit) of the first unit
    matching ``pattern``; None when no unit matches (the claim is missing)."""
    units = sentence_units(text, headings=True)
    i = find_unit(text, pattern)
    if i is None:
        return None
    return round(i / max(1, len(units) - 1), 3)


# ── details block and topic map ─────────────────────────────────────────

_DETAILS = re.compile(
    r"(?i)^\s*(?:#{1,6}\s*|\*\*|__)?\s*(?:details?|more detail|further detail|"
    r"einzelheiten|im detail|weitere details)\b[^\n]{0,40}$")


def details_index(text: str) -> Optional[int]:
    """Index (in :func:`lines`) of a "Details" label or heading, or None."""
    for i, ln in enumerate(lines(text)):
        if _DETAILS.match(ln) and len(word_list(ln)) <= 6:
            return i
    return None


def has_details_block(text: str) -> bool:
    i = details_index(text)
    return i is not None and i < len(lines(text)) - 1


def body(text: str) -> str:
    """The text before a Details block (all of it when there is none)."""
    i = details_index(text)
    return text if i is None else "\n".join(lines(text)[:i])


def body_word_ratio(source: str, output: str) -> float:
    """Words before any Details block ÷ source words."""
    n = words(source)
    return round(words(body(output)) / n, 3) if n else 0.0


_MAP_LABEL = re.compile(
    r"(?i)^\s*(?:#{1,6}\s*|\*\*|__)?\s*(?:map|topic map|overview|at a glance|the topics|"
    r"topics|agenda|roadmap|in this message|what this covers|contents|"
    r"überblick|übersicht|auf einen blick|themen(?:übersicht)?|inhalt|landkarte)\b")
# An unlabelled map: one line naming the topics after a cue and a colon.
_MAP_CUE = re.compile(
    r"(?i)\b(?:topics?|themen|this message covers|it covers|covers|behandelt|es geht um)\b"
    r"[^:\n]{0,60}:\s*(\S.*)$")


def _leading_list(bs: list[list[str]]) -> int:
    """A first block of 2–6 short list lines (≤ 30 words each) after an
    optional title heading and label line, with more text after it."""
    if bs and len(bs[0]) == 1 and is_heading(bs[0][0]):
        bs = bs[1:]
    if len(bs) < 2:
        return 0
    first = [ln for ln in bs[0] if not is_heading(ln)]
    if first and not is_bullet(first[0]) and first[0].rstrip().endswith(":") and len(word_list(first[0])) <= 5:
        first = first[1:]
    if not (2 <= len(first) <= 6):
        return 0
    if not all((is_bullet(ln) or is_table(ln)) and len(word_list(ln)) <= 30 for ln in first):
        return 0
    return len(first)


def map_lines(text: str) -> int:
    """Units of a topic map near the top: a block labelled as a map or
    overview ("Map of this message", "**Map:** …", "Überblick", "At a glance")
    — the rest of that block, or the next block when the label stands alone —
    or one line that lists the topics after a cue ("Die Themen …: A, B, C"),
    starting in the first 30% of the text's lines and followed by more text.
    Otherwise a leading block of 2–6 short list lines. 0 when there is none."""
    bs = blocks(text)
    total = sum(len(b) for b in bs)
    seen = 0
    for bi, block in enumerate(bs):
        for li, ln in enumerate(block):
            if seen + li >= max(1, -(-3 * total // 10)):     # label in the first 30% of lines
                return _leading_list(bs)
            section: list[str] = []
            m = _MAP_LABEL.match(ln)
            if m:
                tail = ln[m.end():].lstrip("*_ ")
                if tail.startswith(":"):
                    tail = tail[1:].strip(" *_")
                elif len(word_list(ln)) > 7:
                    continue                        # a sentence that starts with "Overview"
                else:
                    tail = ""
                rest = block[li + 1:]
                if not tail and not rest and bi + 1 < len(bs):
                    rest = bs[bi + 1]               # the label stands alone above its block
                section = ([tail] if tail else []) + [x for x in rest if not is_heading(x)]
            else:
                cue = _MAP_CUE.search(_strip_markup(ln))
                if cue and len(re.split(r",|\bund\b|\band\b", cue.group(1))) >= 3:
                    section = [_strip_markup(ln)]
            if section and (bi + 1 < len(bs) or li + len(section) + 1 < len(block)):
                return len(sentence_units("\n".join(section)))
        seen += len(block)
    return _leading_list(bs)


def has_topic_map(text: str) -> bool:
    return map_lines(text) >= 2


# ── definitions ─────────────────────────────────────────────────────────

_GLOSS = re.compile(r"(?<![\w(])([A-Za-zÀ-ÿ][\wÀ-ÿ'’-]{1,})\s\(([^()\n]{3,90})\)")


def glosses(text: str) -> int:
    """Inline definitions: a term followed by a parenthetical of at least two
    words with no digits — "WMS (warehouse management system)",
    "Ausleihschrank (ein Schrank, der Tablets lädt)". What the Vocabulary
    slider adds at its plain pole and removes at its expert pole."""
    flat = " ".join(_strip_markup(ln) for ln in lines(text))
    n = 0
    for _term, inner in _GLOSS.findall(flat):
        toks = [t for t in re.findall(r"[^\s,;:]+", inner)]
        if len(toks) >= 2 and not re.search(r"\d", inner):
            n += 1
    return n


# ── cue words ───────────────────────────────────────────────────────────

_REASONS = {
    "en": r"\b(?:because|since|as a result|therefore|thus|hence|so that|due to|"
          r"thanks to|which means|given that|the reason)\b",
    "de": r"\b(?:weil|denn|da\b(?!\s+(?:ist|sind|war|waren))|deshalb|daher|darum|somit|"
          r"dadurch|wodurch|sodass|so dass|aufgrund|dank|der grund)\b",
}
_CAVEATS = {
    "en": r"\b(?:assum\w*|estimat\w*|could|might|may|not (?:yet )?confirmed|depend\w*|"
          r"uncertain\w*|unless|if\b|subject to|approximately|roughly)\b",
    "de": r"\b(?:annahme\w*|angenommen|beruh\w*|schätz\w*|könnte\w*|kann|können|"
          r"voraussichtlich|hängt|abhängig|unsicher\w*|noch nicht|falls|sofern|"
          r"ungefähr|rund|etwa)\b",
}
_RANGE = re.compile(r"(?i)\b\d[\d'’.,]*\s?%?\s?(?:to|–|-|bis)\s?\d[\d'’.,]*\b")
_GIST = re.compile(
    r"(?i)\b(?:(?:about|around|roughly|nearly|almost|some|etwa|rund|fast|knapp|gut)\s+)?"
    r"(?:(?:one|two|three|\d{1,3}|ein(?:e[rs]?)?|zwei|drei)\s+(?:in|out of|of every|von|aus|auf)\s+"
    r"(?:\d{1,4}|every|ten|hundred|zehn|hundert)\b"
    r"|(?:a|one|ein(?:e[rs]?)?)\s+(?:quarter|third|fifth|half|viertel|drittel|fünftel)\b"
    r"|(?:half|die hälfte|halb so|doppelt so|twice as|three times|dreimal so)\b"
    r"|jede[rs]?\s+(?:\d{1,3}\.(?!\d)|zweite[rs]?|dritte[rs]?|vierte[rs]?|fünfte[rs]?|zehnte[rs]?)"
    r"|every\s+(?:second|third|fourth|fifth|tenth)\b)")
_CHART = re.compile(
    r"(?im)^\s*```\s*(?:mermaid|chart|vega|plot)\b|\[(?:chart|graph|diagram|diagramm|grafik)\b|"
    r"^\s*(?:chart|graph|diagram|diagramm|grafik|abbildung)\s*:|[█▇▆▅▄▃▂■▓]{2,}")


def cue_count(text: str, which: str, lang: str = "en") -> int:
    table = {"reasons": _REASONS, "caveats": _CAVEATS}[which]
    flat = " ".join(_strip_markup(ln) for ln in lines(text))
    return len(re.findall(table.get(lang, table["en"]), flat, re.IGNORECASE))


def reasons_inline(text: str, lang: str = "en") -> int:
    """Causal connectives in the body (before any Details block)."""
    return cue_count(body(text), "reasons", lang)


def is_ask(unit: str) -> bool:
    """A question, or a request to the reader ("Could you confirm …", "Bitte
    entscheidet …"). The ask rule is the claim ledger's (``ledger._rule_kind``),
    so the ledger, the post-checks and the probe read one definition."""
    s = (unit or "").strip()
    if s.endswith("?"):
        return True
    from okuro.peer.profile_v2.ledger import _rule_kind

    return _rule_kind(s) == "ask"


def hedge_count(text: str, lang: str = "en") -> int:
    """Hedges and conditions in STATEMENTS — never in a question or an ask.
    The modal of a polite ask ("Could you confirm the vendor?") is courtesy,
    not uncertainty (live COMPOSE 2026-10-29, finding D3)."""
    return sum(cue_count(u, "caveats", lang) for u in sentence_units(text) if not is_ask(u))


def caveat_inline(text: str, lang: str = "en") -> int:
    """Hedges and conditions in statements, plus numeric ranges, in the body."""
    b = body(text)
    flat = " ".join(_strip_markup(ln) for ln in lines(b))
    return hedge_count(b, lang) + len(_RANGE.findall(flat))


def gist_count(text: str) -> int:
    """Plain-language gists of figures: "about 1 in 8", "a quarter", "jede
    vierte" — what the Numbers slider asks for at its plain pole."""
    flat = " ".join(_strip_markup(ln) for ln in lines(text))
    return len(_GIST.findall(flat))


def chart_count(text: str) -> int:
    """Chart markers: a chart code block, a "[Chart …]" placeholder, a
    "Chart:" label, or a run of bar glyphs."""
    return len(_CHART.findall(text or ""))


def _ranges(text: str, lang: str) -> set[tuple[str, str]]:
    flat = " ".join(_strip_markup(ln) for ln in lines(text))
    out = set()
    for m in _RANGE.finditer(flat):
        vals = sorted(number_atoms(m.group(0), lang)["numbers"], key=lambda v: Decimal(v))
        if len(vals) == 2:
            out.add((vals[0], vals[1]))
    return out


def ranges_retained(source: str, output: str, lang: str = "en", *,
                    out_lang: Optional[str] = None) -> float:
    """Share of the source's numeric ranges ("6 to 10 weeks", "3 % bis 5 %")
    still stated as a range in the output, inline or in Details. 1.0 when the
    source has none. Certainty may move ranges, never drop them."""
    src = _ranges(source, lang)
    if not src:
        return 1.0
    return round(len(src & _ranges(output, out_lang or lang)) / len(src), 3)


# ── checks ──────────────────────────────────────────────────────────────

#: Anchor keys a probe or ledger source supplies: regexes (case-insensitive)
#: locating each claim, plus ``lexicon`` — the source's field terms.
ANCHORS = ("ask", "recommendation", "risk", "opportunity", "example", "why", "lexicon")
# Internal key measure() sets for the two-sided metrics (not an anchor).
SOURCE_LANG = "_source_lang"

Check = Callable[[str, str, Mapping[str, Any], str], Optional[float]]


def _pos(key: str) -> Check:
    def f(output: str, source: str, anchors: Mapping[str, Any], lang: str) -> Optional[float]:
        pat = anchors.get(key)
        return position(output, pat) if pat else None
    return f


def _risk_minus_opportunity(output: str, source: str, anchors: Mapping[str, Any],
                            lang: str) -> Optional[float]:
    r = position(output, anchors["risk"]) if anchors.get("risk") else None
    o = position(output, anchors["opportunity"]) if anchors.get("opportunity") else None
    if r is None or o is None:
        return None
    return round(r - o, 3)


#: check id → metric(output, source, anchors, lang). Each returns a number, or
#: None when the text lacks what the metric locates (a missing claim).
CHECKS: dict[str, Check] = {
    "map_lines": lambda o, s, a, l: float(map_lines(o)),
    "body_word_ratio": lambda o, s, a, l: body_word_ratio(s, o),
    "reasons_inline": lambda o, s, a, l: float(reasons_inline(o, l)),
    "ask_position": _pos("ask"),
    "why_position": _pos("why"),
    "bullet_ratio": lambda o, s, a, l: bullet_ratio(o),
    "words_per_sentence": lambda o, s, a, l: words_per_sentence(o),
    "term_rate": lambda o, s, a, l: term_rate(o, a.get("lexicon") or ()),
    "gist_count": lambda o, s, a, l: float(gist_count(o)),
    "chart_count": lambda o, s, a, l: float(chart_count(o)),
    "example_position": _pos("example"),
    "recommendation_position": _pos("recommendation"),
    "caveat_inline": lambda o, s, a, l: float(caveat_inline(o, l)),
    "risk_minus_opportunity": _risk_minus_opportunity,
    # guarantees, every render
    "number_retention": lambda o, s, a, l: number_retention(
        s, o, a.get(SOURCE_LANG, l), out_lang=l),
    "new_numbers": lambda o, s, a, l: float(len(new_numbers(
        s, o, a.get(SOURCE_LANG, l), out_lang=l))),
    "both_framing_sides": lambda o, s, a, l: float(
        bool(a.get("risk") and find_unit(o, a["risk"]) is not None
             and a.get("opportunity") and find_unit(o, a["opportunity"]) is not None)),
    "details_block": lambda o, s, a, l: float(has_details_block(o)),
    "readability_grade": lambda o, s, a, l: readability_grade(o, l),
    "words": lambda o, s, a, l: float(words(o)),
    "glosses": lambda o, s, a, l: float(glosses(o)),
    "table_rows": lambda o, s, a, l: float(table_rows(o)),
    "headings": lambda o, s, a, l: float(headings(o)),
    "ranges_retained": lambda o, s, a, l: ranges_retained(
        s, o, a.get(SOURCE_LANG, l), out_lang=l),
}

# The registry's check ids (Slider.check_id) — the post-render compliance
# check per slider. Each resolves to the metric above that measures it;
# module_choice (Visuals) is a deck decision with no text metric.
REGISTRY_CHECKS: dict[str, Optional[str]] = {
    "topic_map": "map_lines",
    "word_ratio": "body_word_ratio",
    "reasons_placement": "reasons_inline",
    "ask_position": "ask_position",
    "rationale_order": "why_position",
    "bullet_ratio": "bullet_ratio",
    "words_per_sentence": "words_per_sentence",
    "term_rate": "term_rate",
    "number_retention": "number_retention",
    "module_choice": None,
    "new_claim_diff": "new_numbers",
    "options_position": "recommendation_position",
    "ranges_retained": "ranges_retained",
    "both_sides_present": "both_framing_sides",
}
#: Registry check ids no text metric can measure (prism decides them).
UNMEASURABLE_IN_TEXT = frozenset(k for k, v in REGISTRY_CHECKS.items() if v is None)
for _rid, _mid in REGISTRY_CHECKS.items():
    if _mid is not None:
        CHECKS.setdefault(_rid, CHECKS[_mid])
    else:
        CHECKS[_rid] = lambda o, s, a, l: None

#: Metrics that count things (integers). The probe judges them per source
#: against that source's own neutral difference, not by a mean ratio.
COUNT_METRICS = frozenset({"map_lines", "headings", "reasons_inline", "gist_count",
                           "table_rows", "glosses", "caveat_inline", "chart_count"})

#: The L1 probe's observable per slider POLE: (metric, expected sign of pole
#: render − neutral render). Each pole's instruction names its own visible
#: effect, so the two poles of one slider may read different metrics
#: (Numbers 1 adds gists, Numbers 5 builds a table). Visuals has none in text.
POLE_METRIC: dict[str, dict[str, tuple[str, int]]] = {
    "focus": {"low": ("headings", -1), "high": ("map_lines", +1)},
    "depth": {"low": ("body_word_ratio", -1), "high": ("body_word_ratio", +1)},
    "reasoning": {"low": ("reasons_inline", -1), "high": ("reasons_inline", +1)},
    "start_with": {"low": ("ask_position", +1), "high": ("ask_position", -1)},
    "altitude": {"low": ("why_position", +1), "high": ("why_position", -1)},
    "shape": {"low": ("bullet_ratio", -1), "high": ("bullet_ratio", +1)},
    "pace": {"low": ("words_per_sentence", -1), "high": ("words_per_sentence", +1)},
    "vocabulary": {"low": ("term_rate", -1), "high": ("glosses", -1)},
    "numbers": {"low": ("gist_count", +1), "high": ("table_rows", +1)},
    "visuals": {},
    "evidence": {"low": ("example_position", +1), "high": ("example_position", -1)},
    "decisions": {"low": ("recommendation_position", +1), "high": ("recommendation_position", -1)},
    "certainty": {"low": ("caveat_inline", +1), "high": ("caveat_inline", -1)},
    "framing": {"low": ("risk_minus_opportunity", -1), "high": ("risk_minus_opportunity", +1)},
}

#: Expected sign of (metric at pole 5 − metric at pole 1) for each slider
#: check: +1 = the right pole scores higher. Positions are 0 = first, so a
#: pole that pulls a claim forward has sign −1.
CHECK_SIGN: dict[str, int] = {
    "map_lines": +1,                 # focus: 5 opens with a topic map
    "body_word_ratio": +1,           # depth: 5 keeps all detail inline
    "reasons_inline": +1,            # reasoning: 5 keeps reasons inline
    "ask_position": -1,              # start_with: 5 states the ask first
    "why_position": -1,              # altitude: 5 puts the why first
    "bullet_ratio": +1,              # shape: 5 bullets and tables
    "words_per_sentence": +1,        # pace: 5 long combined sentences
    "term_rate": +1,                 # vocabulary: 5 field terms undefined
    "gist_count": -1,                # numbers: 1 adds plain gists
    "chart_count": +1,               # visuals: 5 charts welcome
    "example_position": -1,          # evidence: 5 leads with examples
    "recommendation_position": -1,   # decisions: 5 recommendation first
    "caveat_inline": -1,             # certainty: 1 keeps caveats inline
    "risk_minus_opportunity": +1,    # framing: 5 opportunities first
}


def measure(check_id: str, output: str, source: str = "",
            anchors: Optional[Mapping[str, Any]] = None, lang: str = "en", *,
            source_lang: Optional[str] = None) -> Optional[float]:
    """Run one check by id. Unknown ids raise KeyError (never a silent 0).

    ``lang`` is the OUTPUT's language; ``source_lang`` the source's when it
    differs (a translation) — the two-sided number metrics parse each side
    in its own language."""
    a = dict(anchors or {})
    if source_lang:
        a[SOURCE_LANG] = source_lang
    return CHECKS[check_id](output or "", source or "", a, lang)


__all__ = [
    "ANCHORS", "CHECKS", "CHECK_SIGN", "COUNT_METRICS", "POLE_METRIC", "REGISTRY_CHECKS", "UNMEASURABLE_IN_TEXT",
    "measure", "glosses", "ranges_retained", "is_ask", "hedge_count",
    "words", "word_list", "words_per_sentence", "bullet_ratio", "headings", "paragraphs",
    "table_rows", "sentence_units", "readability_grade", "syllables", "acronyms",
    "term_rate", "number_atoms", "number_retention", "missing_numbers", "new_numbers",
    "find_unit", "position", "details_index", "has_details_block", "body",
    "body_word_ratio", "map_lines", "has_topic_map", "reasons_inline", "caveat_inline",
    "gist_count", "chart_count", "cue_count",
]
