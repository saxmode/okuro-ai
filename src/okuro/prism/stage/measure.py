# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Measure a prism two-reader experiment from its beat sheets: per beat sheet the
#   structure and the reader-operation measures, between arms the structural distances
#   against the same-reader rerun noise floor, and every pre-registered direction as a
#   one-sided exact test. Pure: reads files, never builds or calls a model.
# index: parse_facts | parse_show | parse_ledger | ledger_rows | lexicon | deck_metrics | distances |
#   one_sided | experiment
# AGENT_HEADER_END -->
"""What the two-reader proof measures, on beat sheets.

Structure lives in the beat sheet (show.js) and the reader's fact ledger (ledger.txt), so
an experiment rebuilds only up to there (run scope "beats") and measures:

* C2, different structure — opening, section order, selection and length distances between
  two readers, against the 95th percentile of the distances between reruns of ONE reader
  (the noise floor, TRANSLATION RESEARCH R10 §2.4);
* C3, caused by the reader — for each reader operation that a beat sheet can show, a
  measure and a direction fixed before the run (the experiment config), tested one-sided
  between the two arms; and single-operation flips, where only the flipped measure may move.

The measures stand in for people's text checks (profile_v2.checks) on the beat sheet's
spoken lines: words per sentence for pace, field-term rate for vocabulary, the position of
the first claim for start_with, options before the recommendation for decisions, and so on.
"""

from __future__ import annotations

import itertools
import json
import re
import statistics
from pathlib import Path
from typing import Any

FACT = re.compile(r"\bF\d{2,3}\b")
_SAY = re.compile(r"say:\s*'((?:[^'\\]|\\.)*)'")
_SCENE = re.compile(r"^\s*\{ id: '([\w-]+)'.*?\bt:\s*(\d+)", re.M)
_BEAT = re.compile(r"^\s*\{ say:", re.M)
_SENT = re.compile(r"(?<=[.!?])\s+")
_WORD = re.compile(r"[A-Za-zÀ-ÿ0-9][\w'’-]*")
_NUM = re.compile(r"\d[\d'’.,]*")
_RANGE = re.compile(r"\d[\d'’.,]*\s*(?:–|-|to|bis)\s*\d|±|\bbetween\b.{0,30}\band\b", re.I)


def parse_facts(text: str) -> dict[str, Any]:
    """facts.txt: ``CORE: F..`` and ``F07 | sentence | §3 ... | TIER`` lines → core list, fact → section, and
    the fact sentences. A location without § (e.g. OPEN QUESTIONS) becomes a section of its own, numbered
    from 100 in order of appearance."""
    core = FACT.findall(text.split("CORE:", 1)[1].splitlines()[0]) if "CORE:" in text else []
    section: dict[str, int] = {}
    sentence: dict[str, str] = {}
    named: dict[str, int] = {}
    for line in text.splitlines():
        cols = [c.strip() for c in line.split("|")]
        if len(cols) < 3 or not re.fullmatch(r"F\d{2,3}", cols[0]):
            continue
        sentence[cols[0]] = cols[1]
        m = re.search(r"§\s*(\d+)", cols[2])
        section[cols[0]] = int(m.group(1)) if m else named.setdefault(cols[2], 100 + len(named))
    return {"core": core, "section": section, "sentence": sentence}


def parse_show(text: str) -> list[dict[str, Any]]:
    """show.js → beats in order: scene id, scene seconds, the spoken line, the facts its proof cites."""
    beats, scene, secs = [], None, 0
    for line in text.splitlines():
        m = _SCENE.match(line)
        if m:
            scene, secs = m.group(1), int(m.group(2))
            continue
        if _BEAT.match(line):
            say = _SAY.search(line)
            proof = line[line.find("proof:"):] if "proof:" in line else ""
            beats.append({"scene": scene, "scene_t": secs,
                          "say": say.group(1).replace("\\'", "'") if say else "",
                          "refs": FACT.findall(proof)})
    return beats


def parse_ledger(text: str) -> dict[str, str]:
    """ledger.txt FACT LEDGER → fact → screen | spoken | left out."""
    return {f: how for f, (how, _) in ledger_rows(text).items()}


def ledger_rows(text: str) -> dict[str, tuple[str, str]]:
    """ledger.txt FACT LEDGER → fact → (screen | spoken | details | left out, the scene id or reason after it)."""
    part = text.split("FACT LEDGER", 1)[1] if "FACT LEDGER" in text else ""
    out = {}
    for line in part.splitlines():
        m = re.match(r"^\s*(F\d{2,3})\s*\|\s*(screen|spoken|details|left out)\s*(?:\|\s*([^|]*))?", line, re.I)
        if m:
            out[m.group(1)] = (m.group(2).lower(), (m.group(3) or "").strip())
    return out


def lexicon(facts_text: str) -> list[str]:
    """Field terms of a source, frozen before the runs: acronyms and inner-capital names (MCP, SQLite) in the
    fact sentences — never the headers, locations or tiers around them."""
    text = " ".join(parse_facts(facts_text)["sentence"].values())
    words = set(re.findall(r"\b[A-Z][A-Z0-9]{1,}s?\b", text)) | set(re.findall(r"\b[A-Za-z]*[a-z][A-Z]\w*\b", text))
    return sorted(w for w in words if not FACT.fullmatch(w))


def deck_metrics(reader_dir: str | Path, facts: dict[str, Any], terms: list[str],
                 markers: dict[str, str] | None = None, rates: dict[str, str] | None = None,
                 groups: dict[str, list[int]] | None = None) -> dict[str, Any]:
    """Every measure of one reader's beat sheet. ``markers`` = {name: regex} frozen before the run: the
    position of the first spoken line each one matches (e.g. where the recommendation is stated)."""
    rdir = Path(reader_dir)
    beats = parse_show((rdir / "show.js").read_text())
    rows = ledger_rows((rdir / "ledger.txt").read_text()) if (rdir / "ledger.txt").exists() else {}
    ledger = {f: how for f, (how, _) in rows.items()}
    say = " ".join(b["say"] for b in beats)
    words = _WORD.findall(say)
    sentences = [s for s in _SENT.split(say) if _WORD.search(s)]
    n = max(len(beats), 1)
    first_ref = next((i for i, b in enumerate(beats) if b["refs"]), len(beats))
    sec = facts["section"]
    # Where each fact first reaches the reader: the first beat whose proof cites it, else the first beat of the
    # scene its ledger row names (a spoken fact often carries no proof reference).
    first_beat = {}
    for i, b in enumerate(beats):
        first_beat.setdefault(b["scene"], i)
    at: dict[str, int] = {}
    for i, b in enumerate(beats):
        for f in b["refs"]:
            at.setdefault(f, i)
    for f, (how, scene) in rows.items():
        if how in ("screen", "spoken") and scene in first_beat:
            at[f] = min(at.get(f, first_beat[scene]), first_beat[scene])
    order: list[int] = []
    pos: dict[int, float] = {}
    for f, i in sorted(at.items(), key=lambda kv: (kv[1], kv[0])):
        s = sec.get(f)
        if s is not None and s not in order:
            order.append(s)
            pos[s] = i / n
    cited = {f for b in beats for f in b["refs"]}
    used = {f for f, how in ledger.items() if how in ("screen", "spoken")} or cited
    term_hits = sum(len(re.findall(rf"\b{re.escape(t)}\b", say)) for t in terms)
    scenes = []
    for b in beats:
        if not scenes or scenes[-1][0] != b["scene"]:
            scenes.append((b["scene"], b["scene_t"]))
    marker_pos = {}
    for name, rx in (markers or {}).items():
        hit = next((i for i, b in enumerate(beats) if re.search(rx, b["say"], re.I)), None)
        marker_pos[name] = None if hit is None else round(hit / n, 3)
    out_rates = {f"rate:{name}": round(100 * len(re.findall(rx, say, re.I)) / max(len(words), 1), 3)
                 for name, rx in (rates or {}).items()}
    shares = {f"share:{name}": round(sum(1 for f in used if sec.get(f) in secs) / max(len(used), 1), 3)
              for name, secs in (groups or {}).items()}
    return {
        **out_rates, **shares,
        "details_facts": sum(1 for how in ledger.values() if how == "details"),
        "clicks": len(beats), "scenes": len(scenes), "minutes": round(sum(t for _, t in scenes) / 60, 2),
        "marker_pos": marker_pos,
        "opening": beats[first_ref]["refs"] if first_ref < len(beats) else [],
        "first_claim_at": round(first_ref / n, 3),
        "section_order": order, "section_pos": {str(k): round(v, 3) for k, v in pos.items()},
        "used": sorted(used), "screen": sorted(f for f, how in ledger.items() if how == "screen"),
        "facts_used": len(used), "core_missing": sorted(set(facts["core"]) - used),
        "words": len(words), "words_per_sentence": round(len(words) / max(len(sentences), 1), 2),
        "words_per_click": round(len(words) / n, 2),
        "term_rate": round(100 * term_hits / max(len(words), 1), 3),
        "numbers_per_100w": round(100 * len(_NUM.findall(say)) / max(len(words), 1), 3),
        "ranges": len(_RANGE.findall(say)),
    }


def _kendall_distance(a: list[int], b: list[int]) -> float:
    shared = [x for x in a if x in b]
    if len(shared) < 2:
        return 0.0
    rb = {x: i for i, x in enumerate(b)}
    pairs = list(itertools.combinations(shared, 2))
    return round(sum(1 for x, y in pairs if rb[x] > rb[y]) / len(pairs), 3)


def distances(a: dict[str, Any], b: dict[str, Any]) -> dict[str, float]:
    """Structural distance of two beat sheets on four skeleton measures; rewording alone scores 0."""
    ua, ub = set(a["used"]), set(b["used"])
    return {
        "opening": 0.0 if a["opening"][:1] == b["opening"][:1] else 1.0,
        "order": _kendall_distance(a["section_order"], b["section_order"]),
        "selection": round(1 - len(ua & ub) / max(len(ua | ub), 1), 3),
        "length": round(abs(a["clicks"] - b["clicks"]) / max(a["clicks"], b["clicks"], 1), 3),
    }


def _positions(m: dict[str, Any]) -> dict[str, float]:
    return {**m.get("section_pos", {}), **{k: v for k, v in m.get("marker_pos", {}).items() if v is not None}}


def _value(m: dict[str, Any], metric: str) -> float | None:
    """A metric by name; positions by section number or marker name:
    ``gap:3:recommendation`` = position of the recommendation minus position of section 3;
    ``first:3|recommendation`` = whichever of them comes first."""
    p = _positions(m)
    if metric.startswith("gap:"):
        _, a, b = metric.split(":")
        return None if a not in p or b not in p else round(p[b] - p[a], 3)
    if metric.startswith("first:"):
        hits = [p[k] for k in metric[6:].split("|") if k in p]
        return min(hits) if hits else None
    v = m.get(metric)
    return float(v) if isinstance(v, (int, float)) else None


def one_sided(hi: list[float], lo: list[float]) -> float | None:
    """Exact one-sided Mann-Whitney p that ``hi`` is greater than ``lo`` (None when either side is empty)."""
    if not hi or not lo:
        return None
    from scipy.stats import mannwhitneyu
    return round(float(mannwhitneyu(hi, lo, alternative="greater", method="exact").pvalue), 4)


def _pct(xs: list[float], q: float) -> float:
    if not xs:
        return 0.0
    xs = sorted(xs)
    k = (len(xs) - 1) * q
    lo = int(k)
    return round(xs[lo] + (xs[min(lo + 1, len(xs) - 1)] - xs[lo]) * (k - lo), 3)


def experiment(config: dict[str, Any]) -> dict[str, Any]:
    """Measure an experiment. ``config``::

        {"facts": "<facts.txt>", "terms": [...] (frozen; default: lexicon(facts)), "alpha": 0.05,
         "markers": {"recommendation": "<regex>"},     # frozen; positions usable as gap:/first: operands
         "rates": {"definitions": "<regex>"},           # frozen; metric rate:<name> = matches per 100 spoken words
         "groups": {"technical": [2, 4, 5]},            # metric share:<name> = share of main-path facts in those sections
         "arms": {"A": ["<reader dir>", ...], "B": [...], ...},
         "contrast": ["A", "B"],                       # the two readers whose structure must differ
         "predictions": [{"op": "vocabulary", "metric": "term_rate", "higher": "A", "lower": "B"}, ...],
         "flips": [{"arm": "A-vocab", "base": "A", "op": "vocabulary", "metric": "term_rate",
                    "direction": "lower", "held": ["words_per_sentence", ...]}]}
    """
    facts_text = Path(config["facts"]).read_text()
    facts = parse_facts(facts_text)
    terms = config.get("terms") or lexicon(facts_text)
    alpha = float(config.get("alpha", 0.05))
    markers, rates, groups = config.get("markers") or {}, config.get("rates") or {}, config.get("groups") or {}
    arms = {arm: [deck_metrics(d, facts, terms, markers, rates, groups) for d in dirs]
            for arm, dirs in config["arms"].items()}

    def col(arm: str, metric: str) -> list[float]:
        return [v for v in (_value(m, metric) for m in arms.get(arm, [])) if v is not None]

    a, b = config.get("contrast", ["A", "B"])
    within = {k: [] for k in ("opening", "order", "selection", "length")}
    for arm in (a, b):
        for x, y in itertools.combinations(arms[arm], 2):
            for k, v in distances(x, y).items():
                within[k].append(v)
    between = {k: [] for k in within}
    for x in arms[a]:
        for y in arms[b]:
            for k, v in distances(x, y).items():
                between[k].append(v)
    structure = {k: {"noise_p95": _pct(within[k], .95), "between_median": _pct(between[k], .5),
                     "exceeds_noise": _pct(between[k], .5) > _pct(within[k], .95)} for k in within}

    preds = []
    for p in config.get("predictions", []):
        hi, lo = col(p["higher"], p["metric"]), col(p["lower"], p["metric"])
        pv = one_sided(hi, lo)
        preds.append({**p, "higher_mean": round(statistics.fmean(hi), 3) if hi else None,
                      "lower_mean": round(statistics.fmean(lo), 3) if lo else None,
                      "p": pv, "holds": pv is not None and pv < alpha})

    flips = []
    for f in config.get("flips", []):
        flip, base = f["arm"], f["base"]
        lower = f.get("direction", "lower") == "lower"
        moved = one_sided(col(base, f["metric"]), col(flip, f["metric"])) if lower \
            else one_sided(col(flip, f["metric"]), col(base, f["metric"]))
        held = {}
        for m in f.get("held", []):
            up, down = one_sided(col(flip, m), col(base, m)), one_sided(col(base, m), col(flip, m))
            held[m] = {"p_up": up, "p_down": down, "held": not ((up is not None and up < alpha)
                                                                or (down is not None and down < alpha))}
        flips.append({**f, "p_moved": moved, "moved": moved is not None and moved < alpha, "held_measures": held,
                      "only_the_flipped_measure_moved": all(h["held"] for h in held.values())})

    core = {arm: sum(1 for m in ms if m["core_missing"]) for arm, ms in arms.items()}
    held_preds = sum(1 for p in preds if p["holds"])
    return {
        "terms": terms, "n": {arm: len(ms) for arm, ms in arms.items()},
        "decks": arms, "structure": structure,
        "C2_structure_differs": sum(1 for s in structure.values() if s["exceeds_noise"]) >= 2,
        "predictions": preds,
        "C3_share_in_predicted_direction": round(held_preds / len(preds), 3) if preds else None,
        "flips": flips,
        "beat_sheets_missing_core": core,
    }


def main(config_path: str, out_path: str = "") -> dict[str, Any]:
    res = experiment(json.loads(Path(config_path).read_text()))
    if out_path:
        Path(out_path).write_text(json.dumps(res, indent=1, ensure_ascii=False))
    return res
