# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: profile_v2.ledger — the claim ledger for one source text: what a
#   render must carry (tier must) and what it may move to Details (may_demote).
# index: kinds + tiers | source_hash | guess_lang | sentences | atom_claims |
#   rule_claims | llm_claims (cached) | owner_claims | build_ledger
# AGENT_HEADER_END -->
"""The claim ledger: which claims a render may never lose.

A per-person render may move, shorten and reorder. It may not lose the ask, the
decision, the deadline or the amount — and "preserve every fact" plus "bottom
line only" cannot both hold without saying which facts are which (S1 critique
F5). The ledger says it once per source, before any render:

  must        ask · decision · deadline · amount. A render without one is
              BLOCKED (flagged; the owner still gets the text).
  may_demote  everything else. A depth or length op may move it to Details;
              the number guarantee still keeps every figure.

Three sources, merged:

  atom   deterministic — equivalence.extract_atom_spans. Money is an amount
         (must); dates, numbers, percents and links are may_demote here, and
         the render's number guarantee keeps them anyway.
  rule   deterministic sentence rules for asks, decisions and deadlines, in
         en/de/fr/it. They make the must tier hold without a model: "Could you
         approve the vendor change?" is an ask whatever the LLM says.
  llm    ONE extraction call on the isolated structured route (no tools, no
         CLAUDE.md, no owner context), cached by source hash. It finds the
         richer kinds (recommendation, option, risk, opportunity, reason ...)
         that the order checks need. Its kind decides the tier, in code —
         the model never sets a tier.

An owner-confirmed ledger (COMPOSE, one click) replaces all three: the owner is
the authority on what must survive.

Never raises. A failed extraction returns the deterministic ledger with
``partial: True``.
"""

from __future__ import annotations

import hashlib
import re
import threading
from collections import OrderedDict
from typing import Any

LEDGER_VERSION = "ledger-1"

MUST_KINDS: frozenset[str] = frozenset({"ask", "decision", "deadline", "amount"})

# Kinds the extraction may return. The order checks read recommendation /
# option (Decisions), risk / opportunity (Framing), reason (Reasoning),
# example (Evidence), caveat (Certainty).
LLM_KINDS: tuple[str, ...] = (
    "ask", "decision", "deadline", "amount",
    "recommendation", "option", "reason", "risk", "opportunity",
    "caveat", "example", "fact", "background",
)
TIERS: tuple[str, str] = ("must", "may_demote")

# equivalence atom kind -> ledger claim kind
_ATOM_KIND = {"money": "amount", "date": "date", "percent": "number",
              "number": "number", "url": "link"}

_MAX_LLM_CLAIMS = 25
_CACHE_MAX = 256


def tier_for(kind: str) -> str:
    return "must" if kind in MUST_KINDS else "may_demote"


def source_hash(text: str) -> str:
    """Whitespace-insensitive hash of a source: the cache and dedupe key."""
    norm = " ".join((text or "").split())
    return hashlib.sha256(f"{LEDGER_VERSION}\n{norm}".encode("utf-8")).hexdigest()[:16]


# ── language ─────────────────────────────────────────────────────────────

_STOPWORDS = {
    "en": {"the", "and", "is", "are", "to", "of", "we", "you", "will", "for", "this", "that", "with"},
    "de": {"der", "die", "das", "und", "ist", "sind", "wir", "sie", "nicht", "mit", "für", "ein", "eine", "zu"},
    "fr": {"le", "la", "les", "et", "est", "sont", "nous", "vous", "pour", "avec", "une", "des", "du"},
    "it": {"il", "lo", "la", "gli", "e", "è", "sono", "noi", "per", "con", "una", "che", "del"},
}
_WORD = re.compile(r"[a-zà-öø-ÿäöüß]+", re.IGNORECASE)


def guess_lang(text: str | None) -> str | None:
    """'en' | 'de' | 'fr' | 'it' by stopword count, or None when unsure."""
    words = [w.lower() for w in _WORD.findall(text or "")]
    if len(words) < 3:
        return None
    scores = {lang: sum(1 for w in words if w in sw) for lang, sw in _STOPWORDS.items()}
    best = max(scores, key=lambda k: scores[k])
    ranked = sorted(scores.values(), reverse=True)
    if ranked[0] == 0 or ranked[0] == ranked[1]:
        return None
    return best


# ── sentences ────────────────────────────────────────────────────────────

_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[\"'(\[]?[A-ZÀ-ÖØ-Þ0-9])|\n+")
_BULLET = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+")


def sentences(text: str | None) -> list[str]:
    """Sentence units: punctuation splits, line breaks split, bullets strip."""
    out: list[str] = []
    for part in _SPLIT.split(text or ""):
        part = _BULLET.sub("", part or "").strip()
        if part and re.search(r"\w", part):
            out.append(part)
    return out


# ── deterministic claims ─────────────────────────────────────────────────

def atom_claims(text: str) -> list[dict[str, Any]]:
    """One claim per distinct atom, in text order. Money is must."""
    from okuro.peer.equivalence import extract_atom_spans

    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for kind, raw, norm, _start in extract_atom_spans(text):
        if (kind, norm) in seen:
            continue
        seen.add((kind, norm))
        ckind = _ATOM_KIND[kind]
        out.append({"id": f"a{len(out) + 1}", "text": raw.strip(), "kind": ckind,
                    "tier": tier_for(ckind), "source": "atom",
                    "atoms": [[kind, norm]]})
    return out


_ASK_START = re.compile(
    r"^(?:please|kindly|could you|can you|would you|will you|could we|can we|"
    r"let me know|let us know|i need you to|we need you to|"
    r"bitte|könnten sie|können sie|würden sie|könntest du|kannst du|würdest du|"
    r"pourriez-vous|pouvez-vous|pourrais-tu|peux-tu|merci de|veuillez|"
    r"potresti|puoi|potrebbe|può|per favore)\b",
    re.IGNORECASE,
)
_ASK_ANY = re.compile(r"\b(?:please|bitte|s'il vous plaît|per favore)\b", re.IGNORECASE)
_DECISION = re.compile(
    r"\b(?:decide|decision|approve|approval|sign[- ]off|go/no-go|green[- ]light|"
    r"entscheiden|entscheidung|entscheid|freigabe|freigeben|genehmigen|genehmigung|"
    r"décider|décision|approuver|valider|decidere|decisione|approvare)\b",
    re.IGNORECASE,
)
_NEED = re.compile(
    r"\b(?:need|needs|must|have to|has to|required|requires|pending|"
    r"muss|müssen|braucht|brauchen|nötig|doit|doivent|faut|deve|devono|serve)\b",
    re.IGNORECASE,
)
_DEADLINE_WORD = re.compile(
    r"\b(?:by|until|before|no later than|deadline|due|"
    r"bis|spätestens|frist|vor dem|d'ici|avant le|au plus tard|entro|scadenza)\b",
    re.IGNORECASE,
)
_WHEN = re.compile(
    r"\b(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|tomorrow|today|tonight|"
    r"end of (?:the )?(?:day|week|month|quarter)|eod|eow|"
    r"montag|dienstag|mittwoch|donnerstag|freitag|samstag|sonntag|morgen|heute|ende (?:der )?woche|"
    r"lundi|mardi|mercredi|jeudi|vendredi|demain|aujourd'hui|"
    r"lunedì|martedì|mercoledì|giovedì|venerdì|domani|oggi|"
    r"jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec|january|february|march|april|june|"
    r"july|august|september|october|november|december|januar|februar|märz|juni|juli|oktober|dezember)\b",
    re.IGNORECASE,
)


def _rule_kind(sentence: str) -> str | None:
    """ask > decision > deadline for one sentence, or None."""
    from okuro.peer.equivalence import extract_atom_spans

    s = sentence.strip()
    if _ASK_START.search(s) or (s.endswith("?") and _ASK_ANY.search(s)):
        return "ask"
    if s.endswith("?") and re.search(r"\b(?:you|sie|du|vous|tu|lei)\b", s, re.IGNORECASE):
        return "ask"
    if _DECISION.search(s) and _NEED.search(s):
        return "decision"
    # A deadline word with a date or a day right AFTER it ("by 2026-11-20",
    # "bis Freitag"). Anywhere in the sentence was too loose: the smoke of
    # 2026-10-29 read "roll out in January, or extend by three months" as a
    # deadline.
    for m in _DEADLINE_WORD.finditer(s):
        window = s[m.end():m.end() + 28]
        if _WHEN.search(window) or any(k == "date" for k, *_ in extract_atom_spans(window)):
            return "deadline"
    return None


def rule_claims(text: str) -> list[dict[str, Any]]:
    """Sentences the rules call an ask, a decision or a deadline (all must)."""
    out: list[dict[str, Any]] = []
    for s in sentences(text):
        kind = _rule_kind(s)
        if kind:
            out.append({"text": s, "kind": kind, "tier": "must", "source": "rule"})
    return out


# ── LLM extraction (one call, cached) ────────────────────────────────────

LEDGER_SYSTEM = (
    "You split a message into its claims so a later translation can be checked. "
    "A claim is one statement the message makes or one thing it asks. You never "
    "add, merge away or reword facts. Reply with JSON only."
)

_LEDGER_PROMPT = """Split the SOURCE into claims.

Kinds:
- ask: the sender asks the reader to do, answer or confirm something
- decision: a decision that has to be taken
- deadline: when something is due
- amount: a money amount or quantity that is the point of its sentence
- recommendation: what the sender recommends
- option: one of several alternatives on the table
- reason: why something is so or should be done
- risk: a downside, threat or cost
- opportunity: an upside or benefit
- caveat: a limit, condition, range or uncertainty
- example: an example or story
- fact: any other statement
- background: context the reader may already know

Rules:
- One fact is one claim: an ask that names its deadline is ONE claim (kind ask), never also a
  separate deadline claim. Never restate a claim in other words.
- One claim per statement, in source order, at most {max_claims}.
- Write each claim in the source's language, as close to the source wording as possible.
- Keep every number, date and amount exactly as written.
- Never add anything the source does not say.

SOURCE:
---
{text}
---"""

_LEDGER_SCHEMA = {
    "type": "object",
    "required": ["claims"],
    "properties": {
        "claims": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["text", "kind"],
                "properties": {
                    "text": {"type": "string"},
                    "kind": {"type": "string", "enum": list(LLM_KINDS)},
                },
            },
        },
    },
}

_cache: "OrderedDict[str, list[dict[str, Any]]]" = OrderedDict()
_cache_lock = threading.Lock()


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()


def llm_claims(text: str, *, provider: str | None = None) -> tuple[list[dict[str, Any]], str | None]:
    """(claims, error). One structured call per source hash; cached in-process.

    The isolated route: a structured call is ``tool=True`` by construction
    (no MCP, no CLAUDE.md, no output style, no profile hook), and the system
    prompt is the extraction contract above.
    """
    key = source_hash(text)
    with _cache_lock:
        if key in _cache:
            _cache.move_to_end(key)
            return [dict(c) for c in _cache[key]], None
    try:
        from okuro.bridge.structured import invoke_structured

        res = invoke_structured(
            _LEDGER_PROMPT.format(text=text.strip(), max_claims=_MAX_LLM_CLAIMS),
            _LEDGER_SCHEMA, capability="analysis", provider=provider,
            system_prompt=LEDGER_SYSTEM, reasks=1, transport_retries=0,
        )
    except Exception as exc:  # never raise: the deterministic ledger still stands
        return [], f"ledger extraction raised: {exc}"
    if not res.ok:
        return [], f"ledger extraction failed ({res.failure}): {res.error}"
    claims: list[dict[str, Any]] = []
    for raw in (res.data or {}).get("claims") or []:
        t = " ".join(str(raw.get("text") or "").split())
        kind = raw.get("kind") if raw.get("kind") in LLM_KINDS else "fact"
        if t:
            claims.append({"text": t, "kind": kind, "tier": tier_for(kind), "source": "llm"})
        if len(claims) >= _MAX_LLM_CLAIMS:
            break
    with _cache_lock:
        _cache[key] = [dict(c) for c in claims]
        while len(_cache) > _CACHE_MAX:
            _cache.popitem(last=False)
    return claims, None


# ── merge ────────────────────────────────────────────────────────────────

_CONTENT = re.compile(r"[^\W\d_]{3,}", re.UNICODE)


def content_words(text: str) -> set[str]:
    return {w.lower() for w in _CONTENT.findall(text or "")}


def overlap(a: str, b: str) -> float:
    """Share of the SHORTER text's content words found in the other."""
    wa, wb = content_words(a), content_words(b)
    if not wa or not wb:
        return 0.0
    small, big = (wa, wb) if len(wa) <= len(wb) else (wb, wa)
    return len(small & big) / len(small)


def _with_atoms(claim: dict[str, Any]) -> dict[str, Any]:
    from okuro.peer.equivalence import extract_atom_spans

    if "atoms" not in claim:
        claim["atoms"] = sorted({(k, n) for k, _r, n, _s in extract_atom_spans(claim["text"])})
        claim["atoms"] = [list(a) for a in claim["atoms"]]
    return claim


def _merge(llm: list[dict[str, Any]], rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """LLM claims first; a rule must-sentence the LLM missed is added, and an
    LLM claim that IS a rule must-sentence is promoted to must (fail-closed:
    the must tier never depends on the model alone)."""
    merged = [dict(c) for c in llm]
    for r in rules:
        hits = [c for c in merged if overlap(c["text"], r["text"]) >= 0.6]
        if not hits:
            merged.append(dict(r))
            continue
        if not any(c["tier"] == "must" for c in hits):
            best = max(hits, key=lambda c: overlap(c["text"], r["text"]))
            best["tier"] = "must"
            best["kind"] = r["kind"]
            best["promoted_by"] = "rule"
    return merged


def _position(claim_text: str, sents: list[str]) -> int:
    """Index of the source sentence a claim best matches (stable sort key)."""
    if not sents:
        return 0
    scores = [overlap(claim_text, s) for s in sents]
    best = max(scores)
    return scores.index(best) if best > 0 else len(sents)


# Which kind a merged claim keeps: the one that says most about what the
# reader must do (an ask that names its deadline stays an ask).
_KIND_RANK = {k: i for i, k in enumerate((
    "ask", "decision", "deadline", "amount", "recommendation", "option", "risk",
    "opportunity", "caveat", "reason", "example", "fact", "background", "date", "number", "link"))}


def _same_claim(a: dict[str, Any], b: dict[str, Any], sents: list[str]) -> bool:
    """One fact said twice: same source sentence, same numbers and dates,
    and most of the words of the shorter one in the other."""
    if "atom" in (a.get("source"), b.get("source")):
        return False
    if {tuple(x) for x in a.get("atoms") or []} != {tuple(x) for x in b.get("atoms") or []}:
        return False
    if sents and _position(a["text"], sents) != _position(b["text"], sents):
        return False
    return overlap(a["text"], b["text"]) >= 0.6


def dedupe(claims: list[dict[str, Any]], source: str) -> list[dict[str, Any]]:
    """ONE FACT, ONE CLAIM (live COMPOSE 2026-10-29, D1). The extraction once
    split "Could you confirm the print vendor by Friday?" into an ask AND a
    restated deadline, and every render printed both. Two claims that are one
    fact merge into the first: must if either is, the more telling kind
    (ask > decision > deadline > …), the wording closest to the source; the
    absorbed ids are kept in ``merged_from``."""
    sents = sentences(source)
    out: list[dict[str, Any]] = []
    for c in claims:
        twin = next((k for k in out if _same_claim(k, c, sents)), None)
        if twin is None:
            out.append(c)
            continue
        if c.get("tier") == "must":
            twin["tier"] = "must"
        if _KIND_RANK.get(c.get("kind"), 99) < _KIND_RANK.get(twin.get("kind"), 99):
            twin["kind"] = c["kind"]
        best = lambda x: max((overlap(x["text"], s) for s in sents), default=0.0)  # noqa: E731
        if best(c) > best(twin):
            twin["text"] = c["text"]
        twin.setdefault("merged_from", []).append(c.get("id") or c["text"])
    return out


def owner_claims(confirmed: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """An owner-confirmed claim list, validated. ValueError on a bad one."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i, raw in enumerate(confirmed or []):
        if not isinstance(raw, dict):
            raise ValueError(f"ledger claim {i} is not an object")
        cid = str(raw.get("id") or "").strip()
        text = " ".join(str(raw.get("text") or "").split())
        tier = raw.get("tier")
        if not cid or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", cid):
            raise ValueError(f"ledger claim {i}: id must be 1-32 letters, digits, - or _")
        if cid in seen:
            raise ValueError(f"ledger claim {i}: duplicate id {cid!r}")
        if not text:
            raise ValueError(f"ledger claim {cid}: text is empty")
        if tier not in TIERS:
            raise ValueError(f"ledger claim {cid}: tier must be one of {', '.join(TIERS)}")
        seen.add(cid)
        kind = raw.get("kind") if raw.get("kind") in (*LLM_KINDS, "date", "number", "link") else "fact"
        # An atom the owner confirmed stays an atom: it is checked by value,
        # never tagged as a statement.
        source = "atom" if raw.get("source") == "atom" else "owner"
        claim = {"id": cid, "text": text, "tier": tier, "kind": kind, "source": source}
        if isinstance(raw.get("atoms"), list):
            claim["atoms"] = [list(a) for a in raw["atoms"] if isinstance(a, (list, tuple)) and len(a) == 2]
        out.append(_with_atoms(claim))
    return out


def build_ledger(
    text: str,
    *,
    confirmed: list[dict[str, Any]] | None = None,
    use_llm: bool = True,
    provider: str | None = None,
) -> dict[str, Any]:
    """The ledger for one source.

    Returns ``{source_hash, claims:[{id, text, tier, kind, source, atoms}],
    confirmed, partial, error, lang}``. Statement claims get ids c1..cN in
    source order, atom claims a1..aN. ``confirmed`` (owner list) is returned
    as the whole ledger. ValueError only for a malformed ``confirmed``.
    """
    text = text or ""
    base = {"source_hash": source_hash(text), "lang": guess_lang(text)}
    if confirmed is not None:
        return {**base, "claims": dedupe(owner_claims(confirmed), text), "confirmed": True,
                "partial": False, "error": None}

    llm, error = (llm_claims(text, provider=provider) if use_llm and text.strip()
                  else ([], None))
    statements = _merge(llm, rule_claims(text))
    # Source order, so c1..cN read like the message (a rule claim the model
    # missed is appended by _merge, then sorted into place here).
    sents = sentences(text)
    statements.sort(key=lambda c: _position(c["text"], sents))
    for c in statements:
        _with_atoms(c)
    statements = dedupe(statements, text)
    for i, c in enumerate(statements, 1):
        c["id"] = f"c{i}"
        c.pop("merged_from", None)   # extraction duplicates: ids are fresh, nothing to name
    claims = statements + atom_claims(text)
    return {**base, "claims": claims, "confirmed": False,
            "partial": bool(use_llm and text.strip() and error), "error": error}


def must_ids(ledger: dict[str, Any]) -> list[str]:
    return [c["id"] for c in ledger.get("claims") or [] if c.get("tier") == "must"]
