# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Level 3 of the discovery page (redesign P2, plan ba0b1151, owner
#          Q3 "scan-time model-card digest with quote check, card text
#          fallback"). Per interesting model: fetch its model card (README),
#          let an LLM (the bridge — local when it can, never required) write
#          what it does well, its limits and what the card says about use, in
#          plain words, EACH LINE WITH A VERBATIM QUOTE; keep only the lines
#          whose quote is literally in the card. Over the daily budget, or when
#          the LLM fails, keep the card's own limitation / licence sections
#          verbatim instead. Nothing is invented: no card, no digest.
#          FACTS (owner 2026-10-31: Discovery says where a model is strong and
#          how fast it is here): the steps it recommends, whether it makes
#          sound, whether it is uncensored, its download size, what it makes
#          and the timings its card states — each with its quote, checked the
#          same way. Past the cloud budget, and ALWAYS for a hidden
#          row, a LOCAL model reads the card (never a cloud one).
# index:
#   DAILY_BUDGET | TASK_SECONDS | card_url | fetch_card | card_sha
#   validate                      (THE quote check)
#   _norm_map | _gate | _licence_ok (literal match as before; gates read the card around it; licence judged on its sentence)
#   card_sections                 (the no-AI fallback)
#   summarise                     (one LLM call, JSON, bounded re-ask; local when asked)
#   local_reader                  (the local model that reads cards past the budget)
#   build_digests | digests_task  (the pass; daemon task model-digests)
#   digests_for                   (read side: capabilities())
# AGENT_HEADER_END -->
"""Model-card digests for the discovery page.

The page's third level says what a model does well, its limits and why okuro
suggests it — and an owner who reads it must be able to trust that the words
come from the model's own card. So every AI-written line carries the
sentence of the card it rests on, and :func:`validate` drops a line whose
quote is not found in the card text (case and whitespace ignored). A summary
is labelled "okuro's AI summary of the model card" on the page; the quote
shows under it.

The LLM goes through the bridge (:func:`okuro.bridge.invoke.invoke`, via
the shared JSON wrapper with a bounded re-ask), so it runs locally when a
local model serves the capability and never depends on one (decision O3).
A daily budget caps the calls; past it, :func:`card_sections` keeps the
card's own "Limitations" / "License" sections verbatim (kind ``card``).
The pass is its own daemon task (``model-digests``, 08:15): one digest
takes up to two minutes, far beyond the discovery run's ten.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Any, Callable, Iterable, Optional

log = logging.getLogger("okuro.ai_models.digest")

#: Bridge calls per day for LLM digests (a digest is one call plus at most two
#: re-asks). Counted in calls made, failed ones included.
DAILY_BUDGET = 30
#: Card text sent to the LLM.
MAX_CARD_CHARS = 14_000
#: A quote shorter than this proves nothing.
MIN_QUOTE_CHARS = 12
#: A licence statement is a sentence, not a tag.
MIN_LICENCE_QUOTE = 25
MAX_ITEMS = 4
#: The licence words the digest may report — what the CARD says about use.
CARD_LICENCE_STATES = ("commercial", "conditional", "non_commercial")
CAPABILITY = "fast-draft"


def _FACT(kind: str) -> dict:
    """One stated fact: null, or its value with the card's quote."""
    return {"anyOf": [{"type": "null"}, {
        "type": "object", "required": ["value", "quote"],
        "properties": {"value": {"type": kind}, "quote": {"type": "string"}}}]}


SCHEMA: dict = {
    "type": "object",
    "required": ["good", "limits", "licence"],
    "properties": {
        "good": {"type": "array", "maxItems": 6, "items": {
            "type": "object", "required": ["text", "quote"],
            "properties": {"text": {"type": "string"}, "quote": {"type": "string"}}}},
        "limits": {"type": "array", "maxItems": 6, "items": {
            "type": "object", "required": ["text", "quote"],
            "properties": {"text": {"type": "string"}, "quote": {"type": "string"}}}},
        "licence": {"anyOf": [{"type": "null"}, {
            "type": "object", "required": ["state", "quote"],
            "properties": {"state": {"enum": list(CARD_LICENCE_STATES)},
                           "quote": {"type": "string"}}}]},
        "facts": {"type": "object", "properties": {
            "steps": _FACT("integer"), "sound": _FACT("boolean"),
            "uncensored": _FACT("boolean"), "size_gb": _FACT("number"),
            "output": {"anyOf": [{"type": "null"}, {
                "type": "object", "required": ["text", "quote"],
                "properties": {"text": {"type": "string"}, "quote": {"type": "string"}}}]},
            "speed": {"type": "array", "maxItems": 3, "items": {
                "type": "object", "required": ["gpu", "seconds", "quote"],
                "properties": {"gpu": {"type": "string"}, "seconds": {"type": "number"},
                               "quote": {"type": "string"}}}},
        }},
    },
}

#: The schema a LOCAL reader decodes under: the same, with the facts and
#: every fact key REQUIRED (null allowed) — a constrained decoder may not
#: skip the question (measured 2026-10-31: an optional facts was left out on
#: 3 of 3 cards). The cloud route keeps :data:`SCHEMA` (facts optional).
LOCAL_SCHEMA: dict = json.loads(json.dumps(SCHEMA))
LOCAL_SCHEMA["required"] = ["good", "limits", "licence", "facts"]
LOCAL_SCHEMA["properties"]["facts"]["required"] = ["steps", "sound", "uncensored", "size_gb",
                                                   "output", "speed"]

SYSTEM = (
    "You read the model card of an AI model for a non-expert who decides whether to try "
    "the model on his own computer. Use ONLY the card text you are given — nothing you "
    "know from elsewhere.\n"
    "Return JSON: {\"good\": [{\"text\", \"quote\"}], \"limits\": [{\"text\", \"quote\"}], "
    "\"licence\": {\"state\", \"quote\"} | null}.\n"
    "- good: up to 4 things the card says the model does well.\n"
    "- limits: up to 4 limits, risks, requirements or weaknesses the card states. If the "
    "card states none, return an empty list. Never guess.\n"
    "- text: one short plain-English sentence, no jargon (no 'LoRA', 'checkpoint', "
    "'quantization', 'diffusion', 'GGUF', 'safetensors', 'ComfyUI').\n"
    "- quote: the sentence or phrase of the card that supports it, copied EXACTLY, "
    "character for character, 5 to 40 words.\n"
    "- licence: only what a SENTENCE of the card says about how the model may be used "
    "(never the 'license:' metadata line): "
    "commercial (commercial use allowed), conditional (allowed with conditions, e.g. a "
    "revenue limit), non_commercial (no commercial use). null when the card says nothing "
    "about it.\n"
    "- facts: only what the card STATES, each with its quote copied exactly; null (or an "
    "empty list) when the card does not say it: steps (the number of sampling steps it "
    "recommends, the fast setting when it gives several), sound (true when it makes sound or "
    "audio with its video, false when it says it is silent), uncensored (true when it says it "
    "is uncensored, NSFW or unrestricted), size_gb (the download size it states, in GB), "
    "output (one short line: the resolution, length or frame rate it makes), speed (up to 3 "
    "timings it states: the graphics card, the seconds for ONE result, the quote).")


def card_url(catalog_id: str) -> Optional[str]:
    """Where the model card's text is — the source adapter says
    (``Source.card_url``; a Civitai description is not a card)."""
    from .sources import adapter

    src, _, ref = str(catalog_id).partition(":")
    a = adapter(src)
    return a.card_url(ref) if a is not None and ref else None


def fetch_card(catalog_id: str) -> tuple[Optional[str], Optional[str]]:
    """``(text, error)`` of a model's card, from where its source keeps it
    (:func:`card_url`)."""
    url = card_url(catalog_id)
    if not url:
        return None, "no model card for this source"
    from .licence_evidence import _get_text

    return _get_text(url)


def card_sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16]


def _norm(s: str) -> str:
    s = re.sub(r"[*_`#>|\\]", "", str(s))           # markdown marks are not words
    s = s.replace("’", "'").replace("“", '"').replace("”", '"').replace("–", "-").replace("—", "-")
    return re.sub(r"\s+", " ", s).strip().lower()


def _body(card: str) -> str:
    """The card's prose: the YAML front matter (``license: mit`` …) is the
    uploader's metadata, which okuro already reads as the licence tag — a
    quote must come from what the card SAYS."""
    return re.sub(r"\A\s*---\n.*?\n---\s*\n", "", card, flags=re.DOTALL)


#: A quote counts exactly as before: literally in the card, case, whitespace
#: and markdown marks ignored (:func:`_norm`). Looser matching was tried and
#: dropped (2026-11-01): every character it ignored could carry meaning — four
#: critic passes found a flip each time (✅/❌, signs, "?", 1e-5, struck text,
#: sentence joins, ".5") for +13 lines on 24 cards. What is NEW only rejects:
#: each gate reads the CARD around the span the model picked (:func:`_gate`),
#: so the kept set is a subset of the literal one by construction.
_TAG_RE = re.compile(r"</?[A-Za-z][^<>]*>")
#: Struck-through text — "~~allowed~~ prohibited" — is not what the card says.
_STRUCK_RE = re.compile(r"~~.+?~~|<(del|s|strike)\b[^>]*>.*?</\1\s*>", re.IGNORECASE | re.DOTALL)
#: The card's neighbouring tokens, for the gates only: words, numbers, a sign
#: touching a number, ✓ / ✗ marks and any other non-separator character.
_TOKEN_RE = re.compile(
    r"(?P<num>\d+(?:[.,]\d+)*)"
    r"|(?P<word>[^\W\d_]+)"
    r"|(?P<sign>[-−–+](?=\.?\d))"
    r"|(?P<yes>[✓✔✅☑])"
    r"|(?P<no>[✗✘❌🚫⛔❎])"
    r"|(?P<skip>[\s.,;:!\"'()\[\]{}“”‘’«»„*_`#~|/\\\-–—…·•◦▪‣^+​‌‍⁠️])"
    r"|(?P<other>.)", re.DOTALL)
#: A sentence (or table row) ends at . ! ? before a space, or at a line break
#: not followed by a lower-case word — a hard-wrapped sentence goes on.
_ROW_RE = re.compile(r"[.!?](?=\s)|\n(?![ \t]*[a-z(])")
_NEGATORS = frozenset("not no non never without cannot t nor neither none nothing".split())
#: A CJK negation glued to the match ("非商用" → "商用"), which has no word
#: break for :func:`_gate` to see; every other negation is _gate's, by sentence.
_NEG_TAIL = re.compile(r"(?:[非不無无未]|禁止)\s*$")
#: How far the gates look past each end of a match.
_NEAR = 80


def _norm_map(text: str) -> tuple[str, list[int]]:
    """:func:`_norm` of ``text`` and, for each of its characters, where it
    is in ``text`` — the literal match is the same, its place is known."""
    out: list[str] = []
    at: list[int] = []
    swap = {"’": "'", "“": '"', "”": '"', "–": "-", "—": "-"}
    for i, c in enumerate(str(text)):
        if c in "*_`#>|\\":
            continue
        c = swap.get(c, c)
        if c.isspace():
            if out and out[-1] == " ":
                continue
            c = " "
        for low in c.lower():
            out.append(low)
            at.append(i)
    while out and out[0] == " ":
        out.pop(0)
        at.pop(0)
    while out and out[-1] == " ":
        out.pop()
        at.pop()
    return "".join(out), at


def _near(text: str) -> list[tuple[str, int, int]]:
    """(token, start, end) of each token of ``text``, HTML tags blanked."""
    t = _TAG_RE.sub(lambda m: " " * len(m.group(0)), text)
    return [({"yes": "✓", "no": "✗"}.get(m.lastgroup, m.group(0).lower()), m.start(), m.end())
            for m in _TOKEN_RE.finditer(t) if m.lastgroup != "skip"]


def _turns(tok: str) -> bool:
    return tok in _NEGATORS or tok == "✗"


def _gate(body: str, a: int, b: int, *, row: bool = False, polarity: bool = True) -> bool:
    """May the card text ``body[a:b]`` stand for itself? Not when struck
    through or a question; not right after a sign touching its number
    ("+30%" → "30%", "< 5") or a negation / ✗ in its sentence ("Not allowed …"
    → "allowed …"); not right before a "?" or a negation / ✗ in its sentence
    ("Allowed? No." · "Supports ControlNet: No" · "| Audio | ❌ |"); with
    ``row``, not across a sentence or table row. ``polarity=False`` (a
    licence) keeps only the struck-text check: its negation IS the restriction
    ("You may not use this …"), judged on the whole sentence instead."""
    span = body[a:b]
    if any(m.start() < b and a < m.end() for m in _STRUCK_RE.finditer(body)):
        return False
    if not polarity:
        return True
    if "?" in span:
        return False
    if row and _ROW_RE.search(span.rstrip(".!? \t")):
        return False
    left, right = body[max(0, a - _NEAR):a], body[b:b + _NEAR]
    if re.match(r"[$€£]?\.?\d", span) and (left[-1:] in ("+", "-", "−", "–")
                                           or re.search(r"[<>≤≥±≈~]\s*$", left)):
        return False
    before, after = _near(left), _near(right)
    if before and _turns(before[-1][0]) and not _ROW_RE.search(left[before[-1][2]:]):
        return False
    if after and (after[0][0] == "?" or _turns(after[0][0])
                  and not _ROW_RE.search(right[:after[0][1]])):
        return False
    return True


def _sentence(body: str, a: int, b: int) -> str:
    """The whole card sentence(s) the text ``body[a:b]`` sits in."""
    start = max((m.end() for m in _ROW_RE.finditer(body, 0, a)), default=0)
    end = next((m.end() for m in _ROW_RE.finditer(body, b)), len(body))
    if body[start:end].rstrip().endswith("?"):            # a question takes its answer
        end = next((m.end() for m in _ROW_RE.finditer(body, end)), len(body))
    return re.sub(r"\s+", " ", re.sub(r"\*\*|`", "", body[start:end])).strip()


#: A licence statement is a sentence about USE: a licence's name, the rights,
#: who may sell, share, merge or credit it, what it must not be used for.
#: Measured 2026-11-01 on the 377 stored licence reads: 68 were tip jars, Ko-fi
#: links, gallery rules or sampler settings read as a licence — none says a
#: word about use. Each word is anchored to its licence sense ("Apache 2",
#: "is MIT", "terms of use", "for research … only") — "In terms of quality",
#: "Use only 4 steps", "main selling point", "Thanks to the MIT team" and
#: "restricted content" — nor "outperforms … commercial solutions" — are not
#: licence statements (critic pass, 2026-11-01).
_ABOUT_USE = re.compile(
    r"licen[cs]|copyright|royalt|trademark|non[-\s]?commercial|"
    r"commercial(?:ly)?\b[^.]{0,30}?\b(?:use|usage|purposes?|products?|deploy\w*|terms|allowed|"
    r"permitted|prohibited|forbidden|ok|okay|free|grant\w*|rights?|applications?|requires?|"
    r"need\w*)\b|"
    r"\b(?:use|used|using|usage|sell|deploy\w*|purposes?|for|in)\b[^.]{0,30}?\bcommercial|"
    r"\bapache[- ]?2|(?:under|is|are|:)\s+(?-i:MIT)\b|\bbsd[- ]?\d|\b[al]?gpl[- ]?v?\d|"
    r"\bmpl[- ]?2|openrail|\bcc[- ]?(?:by|0)\b|creative\s*commons|public\s+domain|"
    r"\bpermi(?:tted|ssion|ssible)\b|\bauthori[sz]ed\b|prohibit|forbid|"
    r"(?:use|usage)\s+restrictions?|restrict(?:s|ed)?\s+(?:the\s+)?(?:use|usage)|"
    r"terms\s+of\s+(?:use|service)|(?:licen[cs]e|under\s+the)\s+terms|"
    r"\b(?:re)?sell(?:ing)?\b(?!\s+points?)|monetiz|revenue|redistribut|"
    r"attribution(?:\s+(?:is\s+)?required|[- ](?:share|non|no))|(?:with|requires?)\s+attribution|"
    r"(?:give|giving|no|with|without)\s+(?:the\s+)?credit|credit\s+(?:is\s+)?required|"
    r"non-?profit|personal\s+use|private\s+use|"
    r"(?:research|personal|private|educational|academic|evaluation)\b[^.]{0,30}?\bonly\b|"
    r"free\s+(?:to|for)\s+(?:any\s+)?use|do\s+what(?:ever)?\s+you\s+want|"
    r"(?:must|may|shall|should)\s+not\s+be\s+used|"
    r"(?:do\s+not|don't|must\s+not|may\s+not)\s+use\b[^.]{0,40}?\bfor\s+(?:any\s+)?"
    r"(?:commercial|military|warfare|illegal|unlawful|harmful|unethical|imperson|deceptive|"
    r"malicious|surveillance|weapon|political|medical)|"
    r"\b(?:make|making|earn|earning)\s+money|\bfor[\s-]+profit|\bprofit\b|"
    r"kommerziell|commerciale\b|"
    r"商[业用]|商業|権利|权利|許可|许可|禁止|ライセンス|协议|協議",
    re.IGNORECASE)
#: A restriction ON commercial use: "not … commercial", "non-commercial",
#: "commercial use requires / is not / is prohibited", "research … only", NC.
_NO_COMMERCIAL = re.compile(
    r"\bnon[-\s]?commercial|"
    r"(?:\bnot|\bno|\bnever|\bwithout|n't)[\s\-]+(?:\w+[\s\-]+){0,6}?commercial|"
    r"commercial\w*[^.\n]{0,40}\?\s*no\b|"
    r"(?:prohibited|forbidden|banned|not\s+allowed|not\s+permitted)\b[^.]{0,15}?\bcommercial|"
    r"\bsales?\b[^.]{0,20}?\b(?:prohibited|forbidden|not)\b|"
    r"(?:\bno|\bnot)\s+(?:for\s+)?(?:sale|resale|selling)\b|"
    r"commercial\w*\b[^.,;]{0,25}?\b(?:not|prohibited|forbidden|requires?|needs?|excluded|"
    r"restricted|limited|subject)\b|"
    r"(?:research|personal|educational|academic|evaluation|non-?profit)\b[^.]{0,40}?\bonly\b|"
    r"\bonly\b[^.]{0,25}?\b(?:research|personal|educational|academic|non-?commercial|non-?profit)|"
    r"commercial\w*\b[^.]{0,40}?\b(?:contact\s+us|separate\s+licen|written\s+(?:agreement|permission)"
    r"|agreement\s+with)|"
    r"[-\s]nc\b|\bnc[-\s]|禁止[^。]{0,6}商|非商|商[用业業][^。]{0,8}(?:不可|禁止|不得|不能)|不得商|"
    r"(?:do\s+not|don't|must\s+not|may\s+not|cannot|can't|never)\s+(?:re)?sell\b|"
    r"(?:not|n't|never|no)\b[^.]{0,30}?\b(?:make|making|earn|earning)\s+money|"
    r"(?:not|n't|never)\b[^.]{0,20}?\bfor[\s-]+profit|"
    r"nicht[\s-]+kommerziell|non[\s-]+commerciale?|pas\s+d'(?:usage|utilisation)\s+commercial|"
    r"[✗✘❌🚫⛔❎][^.\n]{0,10}?commercial|commercial[^.\n]{0,60}?[✗✘❌🚫⛔❎]|"
    r"commercial[^|\n]{0,40}\|\s*(?:no|not\s+allowed|prohibited)\b|commercial[^.\n:]{0,40}:\s*no\b",
    re.IGNORECASE)
#: Says no restriction at all: "commercial or non-commercial", "no
#: non-commercial clause", "not restricted", "no restrictions on" — read as
#: plain "commercial" / removed before the check.
_EITHER = re.compile(r"commercial\s*(?:or|and|/|&)\s*non[-\s]?commercial|"
                     r"\bno\s+non[-\s]?commercial\s+(?:clause|restriction|limit)\w*|"
                     r"(?:\bnot|\bno|\bwithout|\bnever)\s+(?:\w+\s+){0,2}?"
                     r"(?:restrict|limit|prohibit|forbid|ban)\w*", re.IGNORECASE)


def _licence_ok(lic: Any, context: Optional[str] = None) -> Optional[dict]:
    """A card licence when its sentence (``context``, else its quote) is about
    use and agrees with its state — ``commercial`` with no restriction on
    commercial use, ``non_commercial`` with one (it is the state that moves a
    suggestion, capabilities.suggest_key) — else None. The read side runs it
    on the stored quote, so rows stored before this check stop showing."""
    if not isinstance(lic, dict) or lic.get("state") not in CARD_LICENCE_STATES:
        return None
    s = str(context or lic.get("quote") or "")
    if not _ABOUT_USE.search(s):
        return None
    restricted = bool(_NO_COMMERCIAL.search(_EITHER.sub("commercial", s)))
    if lic["state"] == "commercial" and restricted:
        return None
    if lic["state"] == "non_commercial" and not restricted:
        return None
    return lic


def validate(raw: Any, card: str) -> dict:
    """THE quote check. Keep only the items whose ``quote`` (at least
    :data:`MIN_QUOTE_CHARS`) is literally in the card, case, whitespace and
    markdown marks ignored, at a place the card's own context allows
    (:func:`_gate`); at most :data:`MAX_ITEMS` per list. A licence statement
    survives only with a found quote whose whole sentence is about use and
    agrees with its state (:func:`_licence_ok`); the sentence is what is
    kept."""
    body = _body(card)
    hay, at = _norm_map(body)
    main_hay = _norm(body)
    # the sentence judged and shown never includes struck text (same length,
    # so every place stays where it is)
    unstruck = _STRUCK_RE.sub(lambda m: " " * len(m.group(0)), body)
    raw = raw if isinstance(raw, dict) else {}

    def find(q: Any, *, row: bool = False, polarity: bool = True) -> Optional[tuple[str, str]]:
        """(the quote, the card sentence it sits in) at the first place the
        gates allow, or None."""
        q = str(q or "").strip()
        n = _norm(q)
        if len(n) < MIN_QUOTE_CHARS or n not in main_hay:      # never more than before
            return None
        p = hay.find(n)
        while p >= 0:
            a, b = at[p], at[p + len(n) - 1] + 1
            if ((not polarity or not _NEG_TAIL.search(hay[max(0, p - 12):p]))
                    and _gate(body, a, b, row=row, polarity=polarity)):
                return q, _sentence(unstruck, a, b)
            p = hay.find(n, p + 1)
        return None

    def items(key: str) -> list[dict]:
        out = []
        for it in raw.get(key) or []:
            if not isinstance(it, dict):
                continue
            text = str(it.get("text") or "").strip()
            m = find(it.get("quote")) if text else None
            if m:
                out.append({"text": text[:240], "quote": m[0][:400]})
        return out[:MAX_ITEMS]

    lic = raw.get("licence")
    licence = licence_raw = None
    if isinstance(lic, dict) and lic.get("state") in CARD_LICENCE_STATES:
        q = str(lic.get("quote") or "").strip()
        if len(_norm(q)) >= MIN_LICENCE_QUOTE and _norm(q) in main_hay:
            # exactly what main kept: the RANKING reads this one, so a model is
            # never ranked less restricted than before (fail-closed, critic
            # pass 5); the page shows the gated one below
            licence_raw = {"state": lic["state"], "quote": q[:400]}
            m = find(q, polarity=False)
            if m:
                licence = _licence_ok({"state": lic["state"], "quote": m[1][:400]}, context=m[1])

    def fact(q: Any) -> Optional[str]:
        m = find(q)
        return m[0] if m else None

    def timing(q: Any) -> Optional[str]:
        m = find(q, row=True)
        return m[0] if m else None
    return {"good": items("good"), "limits": items("limits"), "licence": licence,
            "licence_raw": licence_raw, "facts": _facts(raw.get("facts"), fact, timing)}


def _says_time(quote: str, secs: float) -> bool:
    """Does the quote state THIS time with a unit — ``65 s`` / ``4 min`` —
    not merely contain the number (measured 2026-10-31: a "3-step" sigma
    line was read as "3 seconds")?"""
    def num(v: float) -> str:
        return str(int(v)) if float(v).is_integer() else f"{v:g}"

    for value, units in ((secs, r"s|sec|secs|seconds?"), (secs / 60, r"m|min|mins|minutes?")):
        if value <= 0:
            continue
        if re.search(rf"(?<![\d.]){re.escape(num(value))}(?:\.0+)?\s*(?:{units})\b", quote, re.I):
            return True
    return False


#: Plausible ranges of a stated fact; anything outside is a misreading.
_RANGES = {"steps": (1, 200), "size_gb": (0.01, 2000.0)}


#: A graphics card a timing names: "RTX 4090", "RTX PRO 6000", "RTX A6000",
#: "A100", "L40S", "MI300X", "M2 Max" — its model number.
_GPU_RE = re.compile(r"\b(?:rtx|gtx|rx|quadro|titan|tesla)\s*(?:pro\s*)?a?(\d{3,4})|"
                     r"\b[ahlbv](\d{2,3})s?\b|\bmi(\d{3})|\bm([1-5])\s*(?:pro|max|ultra)\b",
                     re.IGNORECASE)


def _gpus(s: str) -> set[str]:
    return {next(g for g in m.groups() if g) for m in _GPU_RE.finditer(s)}


def _facts(raw: Any, found: Callable[[Any], Optional[str]],
           found_row: Optional[Callable[[Any], Optional[str]]] = None) -> dict:
    """The stated facts whose quote is in the card and whose value is
    plausible; a fact that fails either is dropped (never guessed). ``found``
    returns the quote to keep (the card's text) or None (a bare yes/no keeps
    the model's quote); a fact's quote is never cut. A timing's quote comes
    from ``found_row`` (one sentence or table row), and when it names a
    graphics card it names the timing's own (critic pass, 2026-11-01) — a
    quote that names none, its card in the table header, is not checked."""
    raw = raw if isinstance(raw, dict) else {}
    out: dict = {}

    def kept(f: Any, how: Callable[[Any], Any] = found) -> Optional[str]:
        if not isinstance(f, dict):
            return None
        q = how(f.get("quote"))
        return (q if isinstance(q, str) else str(f.get("quote") or "").strip()) if q else None
    for key, kind in (("steps", int), ("sound", bool), ("uncensored", bool), ("size_gb", float)):
        f = raw.get(key)
        q = kept(f)
        if not q:
            continue
        v = f.get("value")
        if kind is bool:
            if not isinstance(v, bool):
                continue
        else:
            try:
                v = kind(v)
            except (TypeError, ValueError):
                continue
            lo, hi = _RANGES[key]
            if not lo <= v <= hi:
                continue
        out[key] = {"value": v, "quote": q[:400]}
    o = raw.get("output")
    q = kept(o) if isinstance(o, dict) and str(o.get("text") or "").strip() else None
    if q:
        out["output"] = {"text": str(o["text"]).strip()[:120], "quote": q[:400]}
    speed = []
    for it in raw.get("speed") or []:
        q = kept(it, found_row or found)
        if not q:
            continue
        try:
            secs = float(it.get("seconds"))
        except (TypeError, ValueError):
            continue
        gpu = str(it.get("gpu") or "").strip()
        named = _gpus(q)
        if (gpu and 0.1 <= secs <= 36_000 and _says_time(q, secs)
                and (not named or named & _gpus(gpu))):
            speed.append({"gpu": gpu[:60], "seconds": secs, "quote": q[:400]})
    if speed:
        out["speed"] = speed[:3]
    return out


_SECTION_RE = re.compile(r"^#{1,4}\s*(.+?)\s*$", re.MULTILINE)
_WANTED = re.compile(r"limitation|bias|risk|out[- ]of[- ]scope|license|licence|intended use",
                     re.IGNORECASE)


def card_sections(card: str, *, max_chars: int = 700) -> list[dict]:
    """The no-AI fallback: the card's own sections on limitations, risks,
    intended use and licence, verbatim (front matter dropped), at most
    ``max_chars`` each."""
    body = _body(card)
    heads = list(_SECTION_RE.finditer(body))
    out = []
    for i, h in enumerate(heads):
        title = h.group(1).strip()
        if not _WANTED.search(title):
            continue
        end = heads[i + 1].start() if i + 1 < len(heads) else len(body)
        text = re.sub(r"<[^>]+>", "", body[h.end():end]).strip()
        if text:
            out.append({"title": title[:80], "text": text[:max_chars]
                        + ("…" if len(text) > max_chars else "")})
    return out[:4]


def summarise(card: str, *, name: str, invoke_fn: Optional[Callable[..., Any]] = None,
              local_model: Optional[str] = None) -> tuple[dict, str]:
    """One digest from one card: ``(validated digest, provider/model)``.
    ``local_model`` = read by THIS local model only (provider local, never a
    cloud route; an answer from anywhere else raises). Raises on a bridge
    failure (the caller falls back to the card)."""
    from okuro.prism.compiler.llm import call_json

    used: dict = {}

    def _invoke(**kw):
        fn = invoke_fn
        if fn is None:
            from okuro.bridge.invoke import invoke as fn  # type: ignore
        if local_model:
            # server-side constrained decoding: a small local model cannot
            # return the wrong shape (measured 2026-10-31: a 7B gave lists
            # where the facts object belongs on 3 of 3 cards without it)
            kw.update(provider="local", model=local_model, response_format="json_schema",
                      json_schema={"name": "model_digest", "schema": LOCAL_SCHEMA})
        res = fn(**kw)
        if isinstance(res, dict):
            if local_model and res.get("success") and res.get("provider") not in (None, "local"):
                raise RuntimeError(f"a local card read was answered by {res.get('provider')}")
            used["by"] = "/".join(str(x) for x in (res.get("provider"), res.get("model")) if x)
        return res

    raw = call_json(system_prompt=SYSTEM,
                    user_prompt=f"Model: {name}\n\nModel card:\n\n{card[:MAX_CARD_CHARS]}",
                    schema=SCHEMA, stage="model-digest", capability=CAPABILITY,
                    timeout=180, max_retries=2, invoke_fn=_invoke)
    return validate(raw, card), used.get("by") or CAPABILITY


def local_reader() -> Optional[str]:
    """The local model that reads cards past the cloud budget and every
    hidden row's card: ``$OKURO_CARD_READER``, else the engine Write picks
    as Best on this computer when it is a local one, else its Quick; None =
    none here. (Measured 2026-10-31 on 4 cards: Write's Quick 7B left most
    facts empty; its Best read them in 4–6 s a card.)"""
    import os

    env = (os.environ.get("OKURO_CARD_READER") or "").strip()
    if env:
        return env
    try:
        from okuro.ai_models.abilities import ability_map

        w = next((a for a in ability_map().get("abilities") or [] if a.get("id") == "write"), None)
    except Exception as exc:  # noqa: BLE001 — no ability map: no local reader
        log.debug("no local reader: %s", exc)
        return None
    for pick in ("best", "quick"):
        eng = str((w or {}).get(pick) or "")
        if eng.startswith("text."):
            return eng
    return None


#: The daemon task this pass runs as; the bridge's spend ledger counts every
#: call it makes today, failures included (okuro.bridge.spend_guard).
TASK_ID = "model-digests"


def calls_today(task: str) -> int:
    from okuro.bridge.spend_guard import calls_today as _calls

    return _calls(task)


def _today_ai(db) -> int:
    r = db.fetchone("SELECT COUNT(*) AS n FROM model_digests WHERE kind = 'ai' "
                    "AND built_at >= datetime('now', '-1 day')")
    return int(r["n"] if r else 0)


def _store(db, cid: str, url: Optional[str], sha: Optional[str], kind: str, digest: dict,
           model: Optional[str] = None, error: Optional[str] = None) -> None:
    db.execute(
        "INSERT INTO model_digests (catalog_id, card_url, card_sha, kind, digest, model, error, "
        "built_at) VALUES (?, ?, ?, ?, ?, ?, ?, datetime('now')) "
        "ON CONFLICT(catalog_id) DO UPDATE SET card_url = excluded.card_url, "
        "card_sha = excluded.card_sha, kind = excluded.kind, digest = excluded.digest, "
        "model = excluded.model, error = excluded.error, built_at = excluded.built_at",
        (cid, url, sha, kind, json.dumps(digest), model, error))


def describe_source(catalog_id: str, source_url: Optional[str] = None,
                    *, get_json=None) -> tuple[Optional[str], Optional[str]]:
    """``(text, error)``: the release's own description, from its source
    adapter (``Source.description``; e.g. a Civitai model's description from
    the Civitai host its page is on)."""
    from .sources import adapter

    src, _, ref = str(catalog_id).partition(":")
    a = adapter(src)
    if a is None or not ref:
        return None, "no source for this row"
    return a.description(ref, source_url, get_json=get_json)


def source_sections(text: str, *, max_chars: int = 1200) -> list[dict]:
    """The source's own words as one section, verbatim, at most ``max_chars``
    (a description has no limitation / licence headings to pick from)."""
    body = _body(str(text or "")).strip()
    if not body:
        return []
    return [{"title": "From the source, word for word",
             "text": body[:max_chars] + ("…" if len(body) > max_chars else "")}]


def build_digests(*, db=None, limit: Optional[int] = None, budget: int = DAILY_BUDGET,
                  max_seconds: Optional[float] = None,
                  fetch: Callable[[str], tuple[Optional[str], Optional[str]]] = fetch_card,
                  describe: Callable[..., tuple[Optional[str], Optional[str]]] = describe_source,
                  invoke_fn: Optional[Callable[..., Any]] = None,
                  ids: Optional[Iterable[str]] = None,
                  local: Optional[str] = None) -> dict:
    """THE scan pass. For the listed, not-installed rows (interesting first,
    best first) that have no AI digest yet, whose card changed, or whose
    digest predates the facts: fetch the card; an AI digest (quote-checked)
    — the cloud route within the daily ``budget`` for an interesting row,
    else the LOCAL reader (``local``: a model id, "auto" =
    :func:`local_reader`, None = none), and only the local one for a hidden
    row; with neither, or when the LLM fails, the card's own sections
    verbatim. A card that cannot be fetched is stored as ``error`` and tried
    again next run. Returns counts."""
    if db is None:
        from okuro.db import get_db

        db = get_db()
    # a hidden row (okuro.ai_models.hidden) is NEVER sent to a cloud model:
    # with a local reader (the daemon task) a LOCAL model reads it (owner
    # 2026-10-31: an isolation's Discovery says where a model is strong and how fast);
    # without one, its source's own words only, verbatim. okuro shows it only
    # where hidden rows are listed
    cols = ("d.catalog_id, d.display_name, d.category, d.variant_tags, d.source_url, "
            "d.interesting, g.card_sha AS old_sha, g.kind AS old_kind, g.digest AS old_digest")
    if ids is None:
        # every row the page lists (owner 2026-10-31: each model shown says
        # where it is strong) — the ones without an AI digest first
        rows = db.fetchall(
            f"SELECT {cols} "
            "FROM model_discoveries d LEFT JOIN model_digests g ON g.catalog_id = d.catalog_id "
            "WHERE (d.judged_at IS NOT NULL OR d.interesting = 1) "
            "AND d.status NOT IN ('installed', 'dismissed') "
            "AND COALESCE(d.install_state, '') != 'present' "
            "ORDER BY (g.kind = 'ai' AND g.digest LIKE '%\"facts\"%' "
            "AND (g.digest NOT LIKE '%\"licence\": {%' OR g.digest LIKE '%\"licence_raw\"%')), "
            "COALESCE(d.interesting, 0) DESC, COALESCE(d.judge_score, 0) DESC, d.catalog_id")
    else:
        want = list(ids)
        rows = db.fetchall(
            f"SELECT {cols} "
            "FROM model_discoveries d LEFT JOIN model_digests g ON g.catalog_id = d.catalog_id "
            f"WHERE d.catalog_id IN ({', '.join('?' for _ in want)})", tuple(want)) if want else []
    from okuro.ai_models.hidden import row_is_hidden
    left = max(0, budget - max(_today_ai(db), calls_today(TASK_ID)))
    reader = local_reader() if local == "auto" else local
    out = {"checked": 0, "ai": 0, "local": 0, "card": 0, "none": 0, "error": 0, "unchanged": 0,
           "budget_left": left, "stopped": None, "reader": reader}
    import time as _time

    t0 = _time.monotonic()
    for r in rows:
        if limit is not None and out["checked"] >= limit:
            break
        if max_seconds is not None and _time.monotonic() - t0 > max_seconds:
            out["stopped"] = "time budget"
            break
        cid = r["catalog_id"]
        out["checked"] += 1
        hidden = row_is_hidden(dict(r))
        url = card_url(cid)
        if url is None:
            # a source without a card (Civitai): its own description
            url = r["source_url"] or None
            text, err = describe(cid, r["source_url"])
        else:
            text, err = fetch(cid)
        if text is None:
            _store(db, cid, url, None, "error" if url else "none", {}, error=err)
            out["error" if url else "none"] += 1
            continue
        sha = card_sha(text)
        old = str(r["old_digest"] or "")
        # current = has the facts, and a licence it shows was judged on its
        # sentence (licence_raw is stored with it); else read again
        has_facts = '"facts"' in old and ('"licence": {' not in old or '"licence_raw"' in old)
        if sha == r["old_sha"] and r["old_kind"] == "ai" and has_facts:
            out["unchanged"] += 1
            continue
        if sha == r["old_sha"] and r["old_kind"] == "card" and left <= 0 and not reader:
            out["unchanged"] += 1
            continue
        if reader and (hidden or left <= 0 or not r["interesting"]):
            # the LOCAL reader: every hidden row (never a cloud route) and
            # whatever the cloud budget does not reach
            try:
                d, by = summarise(text, name=r["display_name"] or cid, invoke_fn=invoke_fn,
                                  local_model=reader)
                if d["good"] or d["limits"] or d.get("licence_raw") or d["facts"]:
                    _store(db, cid, url, sha, "ai", d, model=by)
                    out["local"] += 1
                    continue
            except Exception as exc:  # noqa: BLE001 — the card fallback still runs
                log.warning("local digest of %s failed, no more local digests this run: %s",
                            cid, exc)
                reader = None
        elif left > 0 and not hidden:
            # The budget counts CALLS MADE, before the outcome is known: a
            # failed or empty digest spends the same as a good one. Counting
            # only stored digests let a failing provider be called ~1,100
            # times a day against a budget of 30 (spend check, 2026-10-08).
            before = calls_today(TASK_ID)
            try:
                d, by = summarise(text, name=r["display_name"] or cid, invoke_fn=invoke_fn)
                if d["good"] or d["limits"] or d.get("licence_raw"):
                    _store(db, cid, url, sha, "ai", d, model=by)
                    out["ai"] += 1
                    continue
            except Exception as exc:  # noqa: BLE001 — the card fallback still runs
                # A provider that failed is not asked again in this pass.
                log.warning("digest of %s failed, no more AI digests this run: %s", cid, exc)
                left = 0
            finally:
                left -= max(1, calls_today(TASK_ID) - before)
        secs = card_sections(text) or (source_sections(text) if hidden else [])
        _store(db, cid, url, sha, "card" if secs else "none", {"sections": secs})
        out["card" if secs else "none"] += 1
    out["budget_left"] = max(0, left)
    return out


#: The daemon task's wall-clock budget (its timeout is an hour). One LLM
#: digest took 18–120 s through the bridge (measured 2026-10-07, 5 cards).
TASK_SECONDS = 45 * 60


def digests_task() -> str:
    """Daemon entry for ``model-digests`` (daily, after the 06:45 discovery
    run): the pass within :data:`TASK_SECONDS`. Cards that could not be
    fetched make it partial, never failed."""
    from okuro.system.job_status import JobPartial

    r = build_digests(max_seconds=TASK_SECONDS, local="auto")
    text = (f"model-digests: {r['ai']} summarised, {r.get('local', 0)} read locally, "
            f"{r['card']} card text, {r['none']} no card, "
            f"{r['unchanged']} unchanged, {r['error']} not fetched; budget left "
            f"{r['budget_left']}" + (f"; stopped: {r['stopped']}" if r["stopped"] else ""))
    if r["error"] and not (r["ai"] or r.get("local") or r["card"] or r["unchanged"]):
        raise JobPartial(text, done=0, failed=r["error"])
    return text


def digests_for(db, ids: Iterable[str]) -> dict[str, dict]:
    """catalog_id → ``{kind, card_url, built_at, model, good, limits,
    licence, sections, facts}`` for the rows that have one (kinds ai / card)."""
    ids = [i for i in ids if i]
    if not ids:
        return {}
    try:
        rows = db.fetchall(
            "SELECT catalog_id, kind, card_url, digest, model, built_at FROM model_digests "
            f"WHERE kind IN ('ai', 'card') AND catalog_id IN ({', '.join('?' for _ in ids)})",
            tuple(ids))
    except Exception:  # noqa: BLE001 — table predates 191
        return {}
    out = {}
    for r in rows:
        try:
            d = json.loads(r["digest"] or "{}")
        except ValueError:
            continue
        page = (r["card_url"] or "").replace("/resolve/main/README.md", "")
        out[r["catalog_id"]] = {"kind": r["kind"], "card_url": page or None,
                                "built_at": r["built_at"], "model": r["model"],
                                "good": d.get("good") or [], "limits": d.get("limits") or [],
                                "licence": _licence_ok(d.get("licence")),
                                # what the ranking reads: main's read, ungated
                                "licence_rank": (d.get("licence_raw")
                                                 or d.get("licence") or {}).get("state"),
                                "sections": d.get("sections") or [],
                                "facts": d.get("facts") or {}}
    return out


__all__ = ["DAILY_BUDGET", "TASK_SECONDS", "digests_task", "SCHEMA", "LOCAL_SCHEMA", "local_reader", "card_url", "fetch_card", "card_sha", "validate",
           "card_sections", "summarise", "build_digests", "digests_for"]
