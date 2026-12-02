# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: profile_v2.checks — post-check a render against its TranslationSpec
#   (every slider op, every practical line, the guarantees, the must-claims),
#   one repair turn naming the failing checks, and the receipt.
# index: claim presence | slider checks | practical checks | guarantees |
#   run_checks | repair_prompt | render_checked (render → check → repair → receipt)
# AGENT_HEADER_END -->
"""Did the render do what its spec said? Checked, not hoped.

The numbers come from profile_v2.metrics (X1's — the same functions the L1
probe reads, so a receipt and an allowlist verdict cannot disagree about what
was measured). This module decides the TARGET per slider value and turns a
miss into a repair instruction.

CLAIMS ARE FOUND BY TAG, NOT BY WORDING. The render prompt lists the ledger's
statement claims and asks the model to tag the sentence carrying each one
("... by Friday. [[c2]]"). A tag is language-independent, so a German render of
an English source is checkable without a translation judge; the tags are
stripped before anyone sees the text. A claim counts as present when its tag
is there AND every number or date it states is in the text. A render with no
tags at all (the model ignored the instruction) falls back to word overlap
when the output is in the source's language, and to MISSING otherwise —
fail-closed for must-claims (labelled ``method`` per claim).

BLOCKS (contract §5): a missing must-claim or a failed access need. The text
is still returned — to the owner, flagged ``blocked`` — never silently.

One repair turn, never more: every failing check is named with its value and
target. The repaired text is kept only if it breaks nothing the first one had
in a guarantee, a must-claim or an access need, and blocks no more; otherwise
the first render stands, flagged repair_rejected:<what broke>.
"""

from __future__ import annotations

import re
import time
from typing import Any, Mapping

from okuro.peer.profile_v2 import metrics as M
from okuro.peer.profile_v2.compile import (
    build_prompt, new_nonce, statement_claims, strip_tags, tag_pattern, tag_re, tags_in,
    translator_system,
)
from okuro.peer.profile_v2.ledger import guess_lang, overlap, sentences

# ── language for the metrics: each side in its own (V2 review B1) ────────

def metric_langs(spec: Mapping[str, Any], text: str) -> tuple[str, str]:
    """(source language, output language). The source is parsed in the
    ledger's language; the output in the target language or, when the source
    language is kept, the language detected in it. An English "1,250"
    rendered in German as "1.250" is then one value — and a German "1,250"
    (1.25) is a dropped figure, not a kept one."""
    src = _primary(spec["ledger"].get("lang")) or "en"
    out = _primary(spec.get("language")) or _primary(guess_lang(text)) or src
    return src, out


def _primary(tag: str | None) -> str | None:
    return tag.split("-")[0].lower() if tag else None


# ── claim presence ───────────────────────────────────────────────────────

def anchored(tagged: str, nonce: str | None = None) -> str:
    """This render's tags moved inside their sentence ("Friday. [[c2·n]]" →
    "Friday [[c2·n]].") so sentence units and tag positions line up with the
    delivered text."""
    tag = tag_re(nonce).pattern
    return re.sub(rf"([.!?…]+)(\s*)((?:{tag})+)", r"\3\1\2", tagged or "")


def _tag_pattern(ids: list[str], nonce: str | None = None) -> str:
    return tag_pattern(ids, nonce)


def _atoms_kept(claim_text: str, output: str, langs: tuple[str, str]) -> bool:
    need = M.number_atoms(claim_text, langs[0])
    have = M.number_atoms(output, langs[1])
    if not need["numbers"] <= have["numbers"]:
        return False
    return all(d in have["dates"] or any(o[1:] == d[1:] for o in have["dates"])
               for d in need["dates"])


def _url_kept(url: str, output: str) -> bool:
    return url.rstrip("/.,;").lower() in (output or "").lower()


# Names, acronyms and codes: the words of a claim that survive translation.
_ACRONYM = re.compile(r"^[A-ZÄÖÜ]{2,}[A-Z0-9]*s?$")


def key_terms(claim_text: str, src_lang: str) -> set[str]:
    """Translation-stable words of a claim: acronyms, and in an English source
    capitalised words after the first (names) — German capitalises every
    noun, so there only acronyms count."""
    words = re.findall(r"[\w'’-]+", claim_text or "")
    out = set()
    for i, w in enumerate(words):
        if re.search(r"\d", w):
            continue  # numbers are atoms, checked by value
        if _ACRONYM.match(w) or (src_lang == "en" and i > 0 and w[:1].isupper() and len(w) > 2):
            out.add(w.lower())
    return out


def _table_block(tagged_lines: list[str], rx: re.Pattern[str]) -> str | None:
    """The whole table a tag sits in, or None when the tag is not in a table
    row (live COMPOSE D2: a table row may carry a claim's tag, and the
    claim's figures may sit in the table's other rows)."""
    for i, ln in enumerate(tagged_lines):
        if rx.search(ln) and M.is_table(ln):
            lo = i
            while lo > 0 and M.is_table(tagged_lines[lo - 1]):
                lo -= 1
            hi = i
            while hi + 1 < len(tagged_lines) and M.is_table(tagged_lines[hi + 1]):
                hi += 1
            return "\n".join(tagged_lines[lo:hi + 1])
    return None


def _window(units: list[str], cid: str, nonce: str | None = None,
            tagged_lines: list[str] | None = None) -> tuple[str, str] | None:
    """(the tagged unit without tags, that unit ± one neighbour) for the
    first unit carrying ``cid``'s tag, or None. A tag in a table row stands
    for the whole table: both are the table block."""
    rx = re.compile(_tag_pattern([cid], nonce))
    tags = tag_re(nonce)
    block = _table_block(tagged_lines or [], rx)
    if block is not None:
        clean = tags.sub("", block)
        return clean, clean
    for i, u in enumerate(units):
        if rx.search(u):
            own = tags.sub("", u)
            near = tags.sub("", " ".join(units[max(0, i - 1):i + 2]))
            return own, near
    return None


def _tag_evidence(c: Mapping[str, Any], units: list[str], same_lang: bool,
                  langs: tuple[str, str], nonce: str | None = None,
                  tagged_lines: list[str] | None = None) -> dict[str, Any]:
    """A tag counts only with the claim's content near it (V2 review M1).
    Any claim: never a bare tag, and its numbers and dates in the tagged
    sentence or a neighbour. A MUST claim without atoms also needs
    its words in the tagged sentence (same language) or its names/acronyms
    near it (another language); a sentence of 4+ words when a translated
    claim has neither.
    A bare tag never counts."""
    win = _window(units, c["id"], nonce, tagged_lines)
    if win is None:
        return {"present": False, "method": "missing"}
    own, near = win
    if len(M.word_list(own)) == 0:
        return {"present": False, "method": "bare_tag"}
    atoms = M.number_atoms(c["text"], langs[0])
    if atoms["numbers"] or atoms["dates"]:
        ok = _atoms_kept(c["text"], near, langs)
        return {"present": ok, "method": "tag+atoms" if ok else "tag_without_atoms"}
    if c.get("tier") != "must":
        # A may-move claim on a real sentence counts by its tag: a paraphrase
        # ("cheaper" → "costs less") is the render's job, and a miss here
        # only lists it, never blocks.
        return {"present": True, "method": "tag"}
    if same_lang:
        # Words count in the tagged sentence itself: a neighbour shares too
        # many ordinary words to be evidence.
        ok = overlap(c["text"], own) >= 0.34
        return {"present": ok, "method": "tag+words" if ok else "tag_without_claim"}
    terms = key_terms(c["text"], langs[0])
    if terms:
        ok = any(t in near.lower() for t in terms)
        return {"present": ok, "method": "tag+terms" if ok else "tag_without_claim"}
    ok = len(M.word_list(own)) >= 4
    return {"present": ok, "method": "tag_cross_language" if ok else "bare_tag"}


def claim_presence(spec: Mapping[str, Any], tagged: str, text: str,
                   langs: tuple[str, str]) -> dict[str, dict]:
    """{claim_id: {present, method}} for every ledger claim."""
    nonce = spec.get("_nonce")
    tag_ids = {cid for cid, _ in _tags(tagged, nonce)}
    any_tags = bool(tag_ids)
    same_lang = (_primary(spec.get("language")) in (None, _primary(spec["ledger"].get("lang")))
                 or _primary(guess_lang(text)) == _primary(spec["ledger"].get("lang")))
    units = M.sentence_units(anchored(tagged, nonce), headings=True)
    tagged_lines = M.lines(tagged)
    sents = sentences(text)
    out: dict[str, dict] = {}
    for c in spec["ledger"]["claims"]:
        if c.get("source") == "atom":
            ok = (_url_kept(c["text"], text) if c.get("kind") == "link"
                  else _atoms_kept(c["text"], text, langs))
            out[c["id"]] = {"present": ok, "method": "atom"}
            continue
        if c["id"] in tag_ids:
            out[c["id"]] = _tag_evidence(c, units, same_lang, langs, nonce, tagged_lines)
        elif not any_tags and same_lang and sents:
            best = max(overlap(c["text"], s) for s in sents)
            ok = best >= 0.6 and _atoms_kept(c["text"], text, langs)
            out[c["id"]] = {"present": ok, "method": "lexical"}
        else:
            out[c["id"]] = {"present": False, "method": "missing"}
    return out


def _tags(tagged: str, nonce: str | None = None) -> list[tuple[str, int]]:
    return tags_in(tagged, nonce)


def _ids(spec: Mapping[str, Any], kinds: set[str]) -> list[str]:
    return [c["id"] for c in statement_claims(spec) if c.get("kind") in kinds]


# ── slider checks: target per value ──────────────────────────────────────

def _row(cid: str, metric: str, value: Any, target: str, ok: bool | None,
         hard: bool = False, key: str | None = None) -> dict[str, Any]:
    if isinstance(value, float):
        value = round(value, 3)
    return {"id": cid, "key": key, "metric": metric, "value": value, "target": target,
            "pass": ok, "hard": hard}


def _prose_wps(text: str) -> float:
    units: list[str] = []
    for ln in M.lines(text):
        if M.is_bullet(ln) or M.is_table(ln) or M.is_heading(ln):
            continue
        units.extend(M.sentence_units(ln))
    if not units:
        return 0.0
    return round(sum(len(M.word_list(u)) for u in units) / len(units), 2)


# Claim kinds the position metrics locate. Anchors are TAG regexes, so a
# position is found in any output language (metrics.position keeps a tag
# inside its sentence unit).
_ANCHOR_KINDS: dict[str, set[str]] = {
    "ask": {"ask", "decision"},
    "why": {"reason"},
    "recommendation": {"recommendation"},
    "risk": {"risk"},
    "opportunity": {"opportunity"},
    "example": {"example"},
}
_ACTION_KINDS = {"ask", "decision", "option", "recommendation", "deadline"}
_DATA_KINDS = {"fact", "amount", "reason"}


def tag_anchors(spec: Mapping[str, Any]) -> dict[str, str]:
    """metrics.ANCHORS built from the ledger's claim tags."""
    out = {}
    for name, kinds in _ANCHOR_KINDS.items():
        ids = _ids(spec, kinds)
        if ids:
            out[name] = _tag_pattern(ids, spec.get("_nonce"))
    return out


def _pos(anch: str, ids: list[str], nonce: str | None = None) -> float | None:
    return M.position(anch, _tag_pattern(ids, nonce)) if ids else None


def slider_check(plan: Mapping[str, Any], spec: Mapping[str, Any], source: str, text: str,
                 anch: str, langs: tuple[str, str],
                 present: Mapping[str, dict]) -> dict[str, Any]:
    """One slider instruction, checked on the metric its registry check_id
    names. metrics.REGISTRY_CHECKS is THE map (registry check_id → metric,
    X1's; draft r3 §2 "Check" column): the receipt reads the same number the
    metrics module defines for that check. This function only sets the
    TARGET per value."""
    key, v, cid = plan["key"], plan["value"], plan["id"]
    metric = M.REGISTRY_CHECKS.get(cid)
    if metric is None:  # module_choice (Visuals): a deck decision, no text metric
        return _row(cid, "no text metric", None, "decks only", None, key=key)
    anchors = tag_anchors(spec)
    positional = metric.endswith("_position") or metric == "both_framing_sides"
    src_lang, lang = langs
    value = M.measure(cid, anch if positional else text, source, anchors, lang,
                      source_lang=src_lang)
    budget = spec.get("budget") or {}

    def row(target: str, ok: bool | None, shown: Any = value) -> dict[str, Any]:
        return _row(cid, metric, shown, target, ok, key=key)

    if key == "focus":
        if v <= 2:
            mx = 0 if v == 1 else 1
            return row(f"≤ {mx}", value <= mx)
        mn = 2 if v == 5 else 1
        return row(f"≥ {mn}", value >= mn)
    if key == "depth":
        if v <= 2:
            hi = budget.get("ratio_max") or 0.8
            return row(f"≤ {hi}", value <= hi)
        lo = budget.get("ratio_min") or 0.6
        mx, sw = budget.get("max_words"), budget.get("source_words") or 0
        if mx and sw and mx / sw < lo:
            lo = round(mx / sw, 2)  # the length budget wins (r3 precedence)
        return row(f"≥ {lo}", value >= lo)
    if key == "reasoning":
        src = M.cue_count(source, "reasons", src_lang)
        if not src:
            return row("source has no reasons", None)
        if v <= 2:
            mx = 1 if v == 1 else max(1, src // 2)
            return row(f"≤ {mx}", value <= mx)
        mn = src if v == 5 else max(1, (src + 1) // 2)
        return row(f"≥ {mn}", value >= mn)
    if key == "start_with":
        if value is None:
            return row("needs a tagged ask", None)
        if v == 5:
            return row("0 (first sentence)", value == 0)
        if v == 4:
            return row("≤ 0.25", value <= 0.25)
        return row("after context, ≤ 0.5", 0 < value <= 0.5)
    if key == "altitude":
        act = _pos(anch, _ids(spec, _ACTION_KINDS), spec.get("_nonce"))
        if value is None or act is None:
            return row("needs a reason and an action claim", None)
        return row(f"{'<' if v >= 4 else '>'} first action ({act})",
                   value < act if v >= 4 else value > act)
    if key == "shape":
        if v == 1:
            return row("0", value == 0)
        if v == 2:
            return row("≤ 0.3", value <= 0.3)
        if v == 4:
            return row("≥ 0.3", value >= 0.3)
        hd, w = M.headings(text), M.words(text)
        return row("≥ 0.5 · 2–4 headings above 150 words",
                   value >= 0.5 and (w <= 150 or 2 <= hd <= 4), f"{value} · {hd} headings")
    if key == "pace":
        if any(c["rule"] == "shape_high+pace_high" for c in spec.get("conflicts") or []):
            value = _prose_wps(text)   # r3 §4.4: pace applies to prose only
        lo, hi = {1: (0, 12), 2: (0, 16), 4: (16, 99), 5: (20, 30)}[v]
        target = f"≤ {hi}" if lo == 0 else (f"≥ {lo}" if hi == 99 else f"{lo}–{hi}")
        return row(target, lo <= value <= hi, value)
    if key == "vocabulary":
        src = M.term_rate(source)
        if v <= 2:
            mx = round(src * (0.6 if v == 1 else 1.0), 2)
            return row(f"≤ {mx} (source {src})", value <= mx)
        mn = round(src * (1.0 if v == 5 else 0.8), 2)
        return row(f"≥ {mn} (source {src})", value >= mn)
    if key in ("numbers", "certainty"):      # number_retention · ranges_retained
        return row("1.0", value >= 1.0)
    if key == "evidence":                     # new_claim_diff: invented figures
        return row("0", value == 0)
    if key == "decisions":
        opt = _pos(anch, _ids(spec, {"option"}), spec.get("_nonce"))
        if value is None or opt is None:
            return row("needs a recommendation and an option", None)
        return row(f"{'<' if v >= 4 else '>'} first option ({opt})",
                   value < opt if v >= 4 else value > opt)
    if key == "framing":                      # both sides present, same claims
        if not (anchors.get("risk") and anchors.get("opportunity")):
            return row("source names no risk and opportunity", None)
        both = value >= 1 and all(present.get(i, {}).get("present")
                                  for i in _ids(spec, {"risk", "opportunity"}))
        return row("1 (both present)", both)
    return row("unknown slider", None)


# ── practical checks ─────────────────────────────────────────────────────

_EMOJI = re.compile("[\U0001F300-\U0001FAFF☀-➿⬀-⯿]")
_BOX = re.compile(r"[─━│┃┌┐└┘├┤┬┴┼═║╔╗╚╝]{2,}|[█▇▆▅▄▃▂■▓]{2,}")
_ARROWS = re.compile(r"[→⇒←⇐↔⟶➜]")
_CALL = re.compile(r"\b(?:call|phone|video ?call|zoom|anruf\w*|telefon\w*|appel\w*|"
                   r"chiamat\w*|telefonat\w*)\b", re.IGNORECASE)


def access_check(need: str, source: str, text: str, lang: str) -> dict[str, Any]:
    """``lang`` is the output's language."""
    cid = f"access:{need}"
    if need == "easy_language":
        w, g = M.words_per_sentence(text), M.readability_grade(text, lang)
        return _row(cid, "words per sentence / grade", f"{w} / {g}", "≤ 15 / ≤ 9",
                    w <= 15 and g <= 9, hard=True, key="access_needs")
    if need == "screen_reader":
        rows = M.table_rows(text)
        has_rule = any(M.is_table(ln) and not M.table_rows(ln) for ln in M.lines(text))
        bad = len(_EMOJI.findall(text)) + len(_BOX.findall(text))
        ok = bad == 0 and (rows == 0 or has_rule)
        return _row(cid, "emoji/ASCII art · tables without header", f"{bad} · {rows and not has_rule}",
                    "0 · no", ok, hard=True, key="access_needs")
    if need == "audio_version":
        rows, arrows = M.table_rows(text), len(_ARROWS.findall(text))
        return _row(cid, "table rows / arrow symbols", f"{rows} / {arrows}", "0 / 0",
                    rows == 0 and arrows == 0, hard=True, key="access_needs")
    if need == "larger_text":
        longest = max((len(M.word_list("\n".join(b))) for b in M.blocks(text)), default=0)
        return _row(cid, "longest paragraph (words)", longest, "≤ 80", longest <= 80,
                    hard=True, key="access_needs")
    if need == "no_calls":
        n, s = len(_CALL.findall(text)), len(_CALL.findall(source))
        return _row(cid, "call suggestions beyond the source", max(0, n - s), "0", n <= s,
                    hard=True, key="access_needs")
    # captions: a delivery property, not a text property
    return _row(cid, need, None, "applies at delivery", None, hard=True, key="access_needs")


_DE_INFORMAL = re.compile(r"\b(?:du|dich|dir|dein\w*)\b")
_DE_FORMAL = re.compile(r"(?<![.!?]\s)(?<!^)\b(?:Sie|Ihnen|Ihr(?:e[nmrs]?)?)\b", re.MULTILINE)
_FR_INFORMAL = re.compile(r"\b(?:tu|toi|ton|ta|tes|t'|te)\b", re.IGNORECASE)
_FR_FORMAL = re.compile(r"\bvous\b", re.IGNORECASE)


def address_check(value: Mapping[str, str], spec: Mapping[str, Any], text: str) -> dict[str, Any]:
    lang, form = _primary(value.get("lang")), value.get("form")
    out_lang = _primary(spec.get("language")) or _primary(spec["ledger"].get("lang"))
    cid = "address_form"
    if lang != out_lang:
        return _row(cid, f"address form ({lang})", None, "other language", None, key=cid)
    if lang == "de":
        inf, frm = len(_DE_INFORMAL.findall(text)), len(_DE_FORMAL.findall(text))
    elif lang == "fr":
        inf, frm = len(_FR_INFORMAL.findall(text)), len(_FR_FORMAL.findall(text))
    else:
        return _row(cid, f"address form ({lang})", None, "no T/V distinction checked", None, key=cid)
    if form == "formal":
        return _row(cid, "informal pronouns", inf, "0", inf == 0, key=cid)
    return _row(cid, "formal pronouns mid-sentence", frm, "0", frm == 0, key=cid)


# ── guarantees ───────────────────────────────────────────────────────────

def hedge_count(text: str, lang: str) -> int:
    """Hedges in statements, never in a question or an ask — ONE definition,
    metrics.hedge_count (X1 took the D3 rule there, so the post-check and the
    L1 probe count alike). Live COMPOSE 2026-10-29 (D3): the only 'caveat' cue
    of a source was the modal of its polite ask, and a render saying "Please
    confirm…" read as lost uncertainty."""
    return M.hedge_count(text, lang)


def guarantee_checks(spec: Mapping[str, Any], source: str, text: str,
                     langs: tuple[str, str],
                     present: Mapping[str, dict]) -> list[dict[str, Any]]:
    rows = []
    src_lang, lang = langs
    r = M.number_retention(source, text, src_lang, out_lang=lang)
    rows.append(_row("g:numbers", "number retention", r, "1.0", r >= 1.0, key="guarantee"))
    # metrics.new_numbers ignores option/step labels the render adds (X1).
    new = M.new_numbers(source, text, src_lang, out_lang=lang)
    rows.append(_row("g:no_new_numbers", "numbers not in the source", ", ".join(new) or 0, "none",
                     not new, key="guarantee"))
    caveats = _ids(spec, {"caveat"})
    src_hedges = hedge_count(source, src_lang)
    src_ranges = M.ranges_retained(source, "", src_lang) < 1.0
    if caveats or src_hedges or src_ranges:
        kept = all(present.get(i, {}).get("present") for i in caveats)
        hedges = hedge_count(text, lang)
        ranges = M.ranges_retained(source, text, src_lang, out_lang=lang)
        need = 1 if src_hedges else 0
        rows.append(_row("g:uncertainty", "caveat claims kept / hedges / ranges retained",
                         f"{kept} / {hedges} / {ranges}", f"all / ≥ {need} / 1.0",
                         kept and hedges >= need and ranges >= 1.0, key="guarantee"))
    risks, opps = _ids(spec, {"risk"}), _ids(spec, {"opportunity"})
    if risks and opps:
        both = all(present.get(i, {}).get("present") for i in risks + opps)
        rows.append(_row("g:framing", "risks and opportunities kept", both, "all", both,
                         key="guarantee"))
    return rows


# ── run ──────────────────────────────────────────────────────────────────

def run_checks(spec: Mapping[str, Any], source: str, tagged: str,
               nonce: str | None = None) -> dict[str, Any]:
    """Every check for one render. ``tagged`` is the model's text with tags;
    ``nonce`` is the render's tag nonce — only its exact tags count (m4)."""
    spec = {**spec, "_nonce": nonce}
    text = strip_known_tags(spec, tagged)
    langs = metric_langs(spec, text)
    anch = anchored(tagged, nonce)
    present = claim_presence(spec, tagged, text, langs)
    rows: list[dict[str, Any]] = []
    for plan in spec.get("checks_plan") or []:
        if plan["key"] == "access_needs":
            rows.append(access_check(plan["value"], source, text, langs[1]))
        elif plan["key"] == "language":
            got = _primary(guess_lang(text))
            want = _primary(plan["value"])
            ok = None if want not in ("en", "de", "fr", "it") else (got == want if got else None)
            rows.append(_row("language", "detected language", got, want, ok, key="language"))
        elif plan["key"] == "address_form":
            rows.append(address_check(plan["value"], spec, text))
        elif plan["key"] == "length":
            w = M.words(M.body(text))
            rows.append(_row("length", "main-text words", w, f"≤ {plan['value']}",
                             w <= plan["value"], key="length"))
        else:
            rows.append(slider_check(plan, spec, source, text, anch, langs, present))
    rows += guarantee_checks(spec, source, text, langs, present)

    claims = {c["id"]: c for c in spec["ledger"]["claims"]}
    missing_must = [i for i, p in present.items() if not p["present"] and claims[i]["tier"] == "must"]
    missing_may = [i for i, p in present.items()
                   if not p["present"] and claims[i]["tier"] != "must"]
    rows.append(_row("must_claims", "must claims present",
                     f"{sum(1 for c in claims.values() if c['tier'] == 'must') - len(missing_must)}"
                     f"/{sum(1 for c in claims.values() if c['tier'] == 'must')}",
                     "all", not missing_must, hard=True, key="ledger"))
    # BLOCKED (contract §5, V2 review M3): a missing must claim, a failed
    # access need, or a dropped number. The text still reaches the owner as a
    # draft; no caller may deliver it as a translation.
    blocked_reasons = [f"missing must claim {cid}: {claims[cid]['text'][:80]}"
                       for cid in missing_must]
    blocked_reasons += [f"{r['id']}: {r['metric']} {r['value']}, target {r['target']}"
                        for r in rows if r["hard"] and r["pass"] is False and r["id"] != "must_claims"]
    if any(r["id"] == "g:numbers" and r["pass"] is False for r in rows):
        lost = M.missing_numbers(source, text, langs[0], out_lang=langs[1])
        blocked_reasons.append("numbers dropped: " + (", ".join(lost) or "?"))
    flags: list[str] = []
    if blocked_reasons:
        flags.append("blocked")
    for r in rows:
        if r["pass"] is False:
            flags.append({"length": "over_budget", "g:numbers": "numbers_dropped",
                          "g:no_new_numbers": "new_numbers", "g:uncertainty": "uncertainty_lost",
                          "g:framing": "framing_side_lost"}.get(r["id"], f"check_failed:{r['id']}"))
    if spec["ledger"].get("partial"):
        flags.append("ledger_partial")
    if not _tags(tagged, nonce) and statement_claims(spec):
        flags.append("untagged_render")
    return {"text": text, "checks": rows, "missing_must": missing_must,
            "missing_may_demote": missing_may, "claims": present,
            "flags": list(dict.fromkeys(flags)), "blocked_reasons": blocked_reasons}


def strip_known_tags(spec: Mapping[str, Any], tagged: str) -> str:
    """The delivered text: only this render's exact tags removed (m4) — a
    tag-shaped string from the source, or a "[[word]]", stays."""
    return strip_tags(tagged, spec.get("_nonce"))


def failing(result: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [r for r in result["checks"] if r["pass"] is False]


def repair_prompt(prompt: str, tagged: str, result: Mapping[str, Any],
                  spec: Mapping[str, Any]) -> str:
    lines = [f"- {r['id']}: {r['metric']} is {r['value']}, target {r['target']}"
             for r in failing(result)]
    claims = {c["id"]: c["text"] for c in spec["ledger"]["claims"]}
    for cid in result["missing_must"]:
        lines.append(f"- missing must claim [[{cid}]]: {claims.get(cid, '')}")
    return "\n".join([
        prompt, "", "YOUR PREVIOUS VERSION:", "---", tagged.strip(), "---", "",
        "It failed these checks:", *lines, "",
        "Rewrite it once so these checks pass. Keep everything that already passed, "
        "keep the claim tags, and follow the same output rules.",
    ])


def _blocking(result: Mapping[str, Any]) -> int:
    return len(result.get("blocked_reasons") or [])


# Checks a repair may never trade away for a slider: the guarantees, the
# must-claims, and every hard (access) check.
def _guarded(row: Mapping[str, Any]) -> bool:
    return str(row["id"]).startswith("g:") or row["id"] == "must_claims" or bool(row["hard"])


def regressions(first: Mapping[str, Any], second: Mapping[str, Any]) -> list[str]:
    """What the repair broke that the first render had (V2 review M2): a
    guarded check that passed (or did not apply) and now fails, and every
    must claim that was present and is now missing."""
    before = {r["id"]: r["pass"] for r in first["checks"] if _guarded(r)}
    out = [r["id"] for r in second["checks"]
           if _guarded(r) and r["pass"] is False and before.get(r["id"]) is not False]
    out += [f"claim {cid}" for cid in second["missing_must"] if cid not in first["missing_must"]]
    return list(dict.fromkeys(out))


def render_checked(spec: Mapping[str, Any], source: str, *,
                   provider: str | None = None) -> dict[str, Any]:
    """Render on the isolated route → check → at most one repair → receipt.

    Never raises. Returns {success, text, tagged, provider, model,
    duration_ms, error, isolation, receipt:{spec_hash, checks, repaired,
    flags, missing_must, missing_may_demote, dropped}}.
    """
    from okuro.bridge.isolated import invoke_isolated

    system = translator_system()
    nonce = new_nonce()                 # one per render: a source tag cannot spoof (m4)
    prompt = build_prompt(spec, source, nonce)
    start = time.monotonic()
    try:
        res = invoke_isolated(prompt, system_prompt=system, capability="translate",
                              provider=provider)
    except Exception as exc:  # noqa: BLE001 — never raise
        res = {"success": False, "error": f"bridge invoke raised: {exc}"}
    out: dict[str, Any] = {
        "success": bool(res.get("success")), "provider": res.get("provider"),
        "model": res.get("model"), "error": None if res.get("success") else
        (res.get("error") or "bridge returned no output"), "isolation": res.get("isolation"),
        "text": None, "tagged": None, "calls": 1,
    }
    tagged = (res.get("output") or "").strip() if res.get("success") else ""
    if not tagged:
        out["success"] = False
        out["error"] = out["error"] or "bridge returned no output"
        out["duration_ms"] = int((time.monotonic() - start) * 1000)
        out["receipt"] = _receipt(spec, None, repaired=False, extra=["render_failed"])
        return out

    result = run_checks(spec, source, tagged, nonce)
    repaired = False
    extra: list[str] = []
    if failing(result) or result["missing_must"]:
        try:
            res2 = invoke_isolated(repair_prompt(prompt, tagged, result, spec),
                                   system_prompt=system, capability="translate",
                                   provider=provider)
        except Exception as exc:  # noqa: BLE001
            res2 = {"success": False, "error": str(exc)}
        out["calls"] = 2
        tagged2 = (res2.get("output") or "").strip() if res2.get("success") else ""
        if tagged2:
            result2 = run_checks(spec, source, tagged2, nonce)
            # Kept only when it breaks nothing guarded AND blocks no more.
            broke = regressions(result, result2)
            if not broke and _blocking(result2) <= _blocking(result):
                tagged, result, repaired = tagged2, result2, True
                out["provider"] = res2.get("provider") or out["provider"]
                out["model"] = res2.get("model") or out["model"]
            else:
                extra.append("repair_rejected")
                extra += [f"repair_rejected:{b}" for b in broke] or ["repair_rejected:blocking"]
        else:
            extra.append("repair_failed")
        if repaired and failing(result):
            extra.append("repair_incomplete")
    iso = out.get("isolation") or {}
    if iso.get("honoured") is False:
        extra.append("isolation_not_honoured")
    out.update(text=result["text"], tagged=tagged, nonce=nonce,
               duration_ms=int((time.monotonic() - start) * 1000))

    # THE OUTPUT MAY NOT DESCRIBE THE READER (peer.privacy, the owner
    # 2026-09-23): one people-owned checker for every recipient text. Strict
    # refuses — the text is withheld, the receipt says why; lenient reports.
    from okuro.peer.privacy import ProfileWordingLeak, enforce_no_profile_wording

    try:
        if enforce_no_profile_wording(result["text"], surface="profile_v2.render"):
            extra.append("profile_wording_reported")
    except ProfileWordingLeak as exc:
        out.update(success=False, refused=True, text=None, error=str(exc))
        extra.append("profile_wording_refused")
    out["receipt"] = _receipt(spec, result, repaired=repaired, extra=extra)
    return out


def _receipt(spec: Mapping[str, Any], result: Mapping[str, Any] | None, *,
             repaired: bool, extra: list[str]) -> dict[str, Any]:
    result = result or {"checks": [], "missing_must": [], "missing_may_demote": [], "flags": [],
                        "blocked_reasons": []}
    return {
        "spec_hash": spec["spec_hash"],
        "checks": list(result["checks"]),
        "repaired": repaired,
        "flags": list(dict.fromkeys([*result["flags"], *extra])),
        "missing_must": list(result["missing_must"]),
        "missing_may_demote": list(result.get("missing_may_demote") or []),
        "blocked_reasons": list(result.get("blocked_reasons") or []),
        "dropped": list(spec.get("dropped") or []),
        "conflicts": list(spec.get("conflicts") or []),
    }
