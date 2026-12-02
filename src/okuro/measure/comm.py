# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: §COMM before/after — did profile violations fall after the 09-09
#   channel change? Equal-N and baseline windows, every turn re-scored with
#   ONE detector version (the current hook) over its original transcript text.
# index: Turn | load_turns | denominator_start | fisher_two_sided |
#   prose_chars | replay_hook | before_after | run
# AGENT_HEADER_END -->
"""§COMM before/after, as a reproducible measurement.

DATA. ``profile-violations.jsonl`` holds one row per evaluated FIRST DRAFT
(the Stop hook exits on ``stop_hook_active``, so redrafts never log). It has a
denominator only since the first row with an empty violation list: before
commit eea654c59 the hook logged failures only, and any rate from that era is
100% by construction. Rows are counted as turns only when they come from the
stop hook of a real Claude Code transcript; Gemini rows without a path,
``/tmp`` test fixtures, codebase-intel rows (a separate hook that logs only
on violation) and trace-ingest rows (``source: "ingest"``) are excluded and
counted.

WHY RE-SCORE. The detectors changed around the cut (long_paragraph lost 16 of
17 false positives on 09-08, section_numbering became fence-aware on 09-09). A
raw log comparison measures the detector change as much as the behaviour. So
each turn's original text is pulled from its transcript and replayed through
the CURRENT hook template, in a temp dir, with blocking off. Turns whose
transcript has expired are EXCLUDED and counted — never silently scored with
the old detector, which would reintroduce the drift this exists to remove.
Claude Code keeps roughly 30–40 days of transcripts, so the before-window
degrades from about mid-October 2026; the stored evidence keeps the result.

TWO WINDOWS, because they disagree and both are true: the equal-N window
(last N turns before the cut vs the first N after) and the baseline (every
re-scorable turn before the cut). The week before the cut was a spike, which
the equal-N arm inherits.
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from okuro.measure.registry import Outcome, RunContext

#: Committer time of 6f69c4f02 — cognition reaches the per-turn channel. The
#: same day also carried the budget number (e8f33134d) and the block on/off
#: (106de7ba4, e51b1b934, 014515a8d); the cut dates the whole bundle.
CUT = datetime(2026, 9, 9, 12, 41, 59, tzinfo=timezone.utc)

#: Transcript records carry millisecond timestamps, the log floors to seconds.
MATCH_TOLERANCE = timedelta(seconds=120)

#: A detector moved when Fisher two-sided p < ALPHA in BOTH windows.
ALPHA = 0.01

DETECTORS = ("show_ids", "long_paragraph", "items_per_level", "section_numbering",
             "avoid_preamble", "avoid_question_restatement", "reply_volume")

LIMITS = """## Limits — state these wherever the numbers are shown
- **Bundle effect, not proof of cognitive_style.** At least five changes landed on 09-09 within hours: 6f69c4f02 (cognitive block in the per-turn channel), 106de7ba4 + e51b1b934 (reply_volume and section_numbering set to blocking), e8f33134d (the prose budget as a number in the directive and the per-turn block) and 014515a8d (blocking switched off again). They cannot be separated: about 2.7 h of turns lie between the first and the fourth.
- **Observational.** No randomisation; the task mix differs between windows.
- **Population.** Claude Code first drafts only. Codex, Gemini and Cursor have no violation log in this era. Whether teammate or subagent turns fire the Stop hook is not verified.
- **Detector version.** Every counted turn is scored with the hook at the code version recorded above. Turns whose transcript expired are excluded, not scored with an older detector.
- **Retention.** Transcripts expire after roughly 30–40 days; the before-window loses coverage from about mid-October 2026. Stored evidence keeps each run's result."""


@dataclass
class Turn:
    ts: datetime
    transcript_path: str
    first_line: str
    logged: set[str]
    text: Optional[str] = None
    head: Optional[set[str]] = None
    prose: Optional[int] = None
    extra: dict[str, Any] = field(default_factory=dict)


def bucket(violation: Any) -> str:
    s = str(violation).strip()
    head = s.split(None, 1)[0] if s else ""
    return head.rstrip(":").split("=", 1)[0]


def load_turns(log_path: Path, transcripts_root: Path) -> tuple[list[Turn], Counter]:
    """Real stop-hook turns, oldest first, plus a count of what was excluded."""
    kinds: Counter = Counter()
    turns: list[Turn] = []
    root = str(transcripts_root).rstrip("/") + "/"
    if not log_path.is_file():
        return turns, kinds
    with log_path.open() as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
                ts = datetime.strptime(rec["ts"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            except Exception:  # noqa: BLE001
                kinds["malformed"] += 1
                continue
            # Rows the trace-ingest detectors wrote (okuro.trace.detectors) are
            # scored replies of every provider, not Claude Stop-hook first
            # drafts — and a claude-code one exists only where the hook logged
            # nothing, so counting it here would mix two instruments.
            if rec.get("source") == "ingest":
                kinds["ingest_row"] += 1
                continue
            if "detector" in rec and "provider" not in rec:
                kinds["codebase_intel_row"] += 1
                continue
            tp = rec.get("transcript_path") or ""
            if "provider" not in rec:
                kinds["other"] += 1
                continue
            if not tp.startswith(root):
                kinds["no_real_transcript"] += 1
                continue
            kinds["stop_hook_turn"] += 1
            turns.append(Turn(ts, tp, (rec.get("first_line") or "")[:200],
                              {bucket(v) for v in rec.get("violations") or []}))
    turns.sort(key=lambda t: t.ts)
    return turns, kinds


def denominator_start(log_path: Path, transcripts_root: Path) -> Optional[datetime]:
    turns, _ = load_turns(log_path, transcripts_root)
    return _first_clean(turns)


def _first_clean(turns: list[Turn]) -> Optional[datetime]:
    return next((t.ts for t in turns if not t.logged), None)


def fisher_two_sided(a: int, b: int, c: int, d: int) -> float:
    """Exact two-sided p for the 2x2 table [[a, b], [c, d]]."""
    n1, n2, k = a + b, c + d, a + c
    total = n1 + n2

    def lp(x: int) -> float:
        return (math.lgamma(n1 + 1) - math.lgamma(x + 1) - math.lgamma(n1 - x + 1)
                + math.lgamma(n2 + 1) - math.lgamma(k - x + 1) - math.lgamma(n2 - k + x + 1)
                - (math.lgamma(total + 1) - math.lgamma(k + 1) - math.lgamma(total - k + 1)))

    observed = lp(a)
    lo, hi = max(0, k - n2), min(k, n1)
    return min(1.0, sum(math.exp(lp(x)) for x in range(lo, hi + 1) if lp(x) <= observed + 1e-9))


def prose_chars(text: str) -> int:
    """reply_volume's own rule: stripped line lengths, fences and table rows excluded."""
    n, fence = 0, False
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("```"):
            fence = not fence
            continue
        if fence or s.startswith("|"):
            continue
        n += len(s)
    return n


def _first_nonempty(text: str) -> str:
    for line in text.splitlines():
        if line.strip():
            return line.strip()
    return ""


def attach_texts(turns: list[Turn]) -> Counter:
    """Fill ``Turn.text`` from each transcript: the assistant record whose first
    line is the logged one, at or before the logged time (plus tolerance)."""
    cache: dict[str, Optional[list[tuple[datetime, str]]]] = {}
    stat: Counter = Counter()
    for t in turns:
        if t.transcript_path not in cache:
            cache[t.transcript_path] = _assistant_texts(t.transcript_path)
        texts = cache[t.transcript_path]
        if texts is None:
            stat["transcript_missing"] += 1
            continue
        want = t.first_line[:200]
        cands = [txt for (ts, txt) in texts
                 if _first_nonempty(txt)[:200] == want and ts <= t.ts + MATCH_TOLERANCE]
        if not cands:
            stat["text_unmatched"] += 1
            continue
        t.text = cands[-1]
        t.prose = prose_chars(t.text)
        stat["text_found"] += 1
    return stat


def _assistant_texts(path: str) -> Optional[list[tuple[datetime, str]]]:
    out: list[tuple[datetime, str]] = []
    try:
        with open(path) as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except Exception:  # noqa: BLE001
                    continue
                if rec.get("type") != "assistant":
                    continue
                c = (rec.get("message") or {}).get("content")
                if isinstance(c, list):
                    txt = "\n".join(p.get("text", "") for p in c
                                    if isinstance(p, dict) and p.get("type") == "text" and p.get("text"))
                elif isinstance(c, str):
                    txt = c
                else:
                    continue
                if not txt.strip():
                    continue
                try:
                    ts = datetime.fromisoformat((rec.get("timestamp") or "").replace("Z", "+00:00"))
                except ValueError:
                    ts = datetime.min.replace(tzinfo=timezone.utc)
                out.append((ts, txt))
    except (FileNotFoundError, PermissionError):
        return None
    return out


def replay_hook(turns: list[Turn], rules: dict[str, Any], *, workers: int = 8) -> Counter:
    """Score every turn that has text with the CURRENT stop-hook template.

    The template is written to a temp dir with its rules and log paths
    replaced (the body never refuses a reply since 2026-11-28), and one private log per turn (the
    ``OKURO_MEASURE_LOG`` env var), so parallel replays cannot interleave and
    nothing reaches the live store.
    """
    from okuro.sense.providers.claude import PROFILE_COMPLIANCE_HOOK

    stat: Counter = Counter()
    todo = [t for t in turns if t.text is not None]
    with tempfile.TemporaryDirectory(prefix="okuro-measure-") as tmp:
        tmpd = Path(tmp)
        rules = dict(rules)
        rules.update({"violations_log_path": ""})
        rules_path = tmpd / "rules.json"
        rules_path.write_text(json.dumps(rules))
        script = PROFILE_COMPLIANCE_HOOK.replace(
            'os.path.expanduser("~/.okuro/profile-hook-rules.json")', repr(str(rules_path))
        ).replace(
            'os.path.expanduser("~/.okuro/profile-violations.jsonl")',
            'os.environ["OKURO_MEASURE_LOG"]',
        )
        if 'expanduser("~/.okuro' in script:
            raise RuntimeError("hook template still points at the live store — refusing to replay")
        hook = tmpd / "hook.py"
        hook.write_text(script)

        def one(i_turn: tuple[int, Turn]) -> None:
            i, t = i_turn
            transcript = tmpd / f"t{i}.jsonl"
            log = tmpd / f"l{i}.jsonl"
            transcript.write_text(json.dumps(
                {"type": "assistant", "message": {"content": [{"type": "text", "text": t.text}]}}) + "\n")
            env = dict(os.environ, OKURO_MEASURE_LOG=str(log))
            subprocess.run([sys.executable, str(hook)], input=json.dumps({"transcript_path": str(transcript)}),
                           text=True, capture_output=True, timeout=60, env=env)
            if log.is_file():
                rec = json.loads(log.read_text().splitlines()[-1])
                t.head = {bucket(v) for v in rec.get("violations") or []}

        with ThreadPoolExecutor(max_workers=workers) as pool:
            list(pool.map(one, enumerate(todo)))
    for t in todo:
        stat["rescored" if t.head is not None else "hook_skipped"] += 1
    return stat


def _rates(sample: list[Turn]) -> dict[str, int]:
    hits: Counter = Counter()
    for t in sample:
        bs = t.head or set()
        for b in bs:
            hits[b] += 1
        if bs:
            hits["__any__"] += 1
    return dict(hits)


def _compare(before: list[Turn], after: list[Turn]) -> dict[str, Any]:
    nb, na = len(before), len(after)
    hb, ha = _rates(before), _rates(after)
    rows = {}
    for d in DETECTORS + ("__any__",):
        b, a = hb.get(d, 0), ha.get(d, 0)
        rows[d] = {
            "before": b, "after": a,
            "before_pct": round(100 * b / nb, 2) if nb else None,
            "after_pct": round(100 * a / na, 2) if na else None,
            "p": fisher_two_sided(b, nb - b, a, na - a) if nb and na else None,
        }
    return {"n_before": nb, "n_after": na,
            "before_range": [before[0].ts.isoformat(), before[-1].ts.isoformat()] if before else None,
            "after_range": [after[0].ts.isoformat(), after[-1].ts.isoformat()] if after else None,
            "detectors": rows}


def _pct(xs: list[int], q: float) -> Optional[int]:
    if not xs:
        return None
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))]


def _prose_summary(sample: list[Turn]) -> dict[str, Any]:
    xs = [t.prose for t in sample if t.prose is not None]
    return {"n": len(xs), "p50": _pct(xs, .5), "p75": _pct(xs, .75), "p90": _pct(xs, .9),
            "p95": _pct(xs, .95), "ge_1000": sum(x >= 1000 for x in xs),
            "ge_1500": sum(x >= 1500 for x in xs), "ge_2000": sum(x >= 2000 for x in xs)}


_BINS = (0, 250, 500, 750, 1000, 1250, 1500, 1750, 2000, 2500, 3000)


def _histogram(before: list[Turn], after: list[Turn]) -> list[dict[str, Any]]:
    edges = list(_BINS) + [None]
    out = []
    for lo, hi in zip(edges, edges[1:]):
        def inside(x: int) -> bool:
            return x >= lo and (hi is None or x < hi)
        out.append({"bin": f"{lo}-{hi if hi is not None else 'inf'}",
                    "before": sum(1 for t in before if t.prose is not None and inside(t.prose)),
                    "after": sum(1 for t in after if t.prose is not None and inside(t.prose))})
    return out


def _weekly(turns: list[Turn]) -> list[dict[str, Any]]:
    """Logged detectors, whole denominator era — the context both arms sit in."""
    wk: dict[str, Counter] = defaultdict(Counter)
    for t in turns:
        iso = t.ts.isocalendar()
        key = f"{iso[0]}-W{iso[1]:02d}"
        wk[key]["turns"] += 1
        if t.logged:
            wk[key]["any"] += 1
        for b in t.logged:
            wk[key][b] += 1
    return [{"week": k, "turns": w["turns"],
             "any_pct": round(100 * w["any"] / w["turns"], 2),
             "reply_volume_pct": round(100 * w["reply_volume"] / w["turns"], 2)}
            for k, w in sorted(wk.items())]


def _moved(eq: dict, base: dict) -> dict[str, str]:
    """fell / rose / flat per detector: moved only if p < ALPHA in BOTH arms,
    in the same direction."""
    out = {}
    for d in DETECTORS + ("__any__",):
        e, b = eq["detectors"][d], base["detectors"][d]
        sig = all(x["p"] is not None and x["p"] < ALPHA for x in (e, b))
        de = (e["after_pct"] or 0) - (e["before_pct"] or 0)
        db = (b["after_pct"] or 0) - (b["before_pct"] or 0)
        if sig and de < 0 and db < 0:
            out[d] = "fell"
        elif sig and de > 0 and db > 0:
            out[d] = "rose"
        else:
            out[d] = "flat"
    return out


def before_after(
    log_path: Path,
    rules_path: Path,
    transcripts_root: Path,
    *,
    cut: datetime = CUT,
    workers: int = 8,
) -> dict[str, Any]:
    turns, kinds = load_turns(log_path, transcripts_root)
    den = _first_clean(turns)
    era = [t for t in turns if den and t.ts >= den]
    text_stat = attach_texts(era)
    rules = json.loads(rules_path.read_text()) if rules_path.is_file() else {}
    replay_stat = replay_hook(era, rules, workers=workers)

    before_all = [t for t in era if t.ts < cut]
    after_all = [t for t in era if t.ts >= cut]
    before = [t for t in before_all if t.head is not None]
    after = [t for t in after_all if t.head is not None]
    n = min(len(before), len(after))
    eq_b, eq_a = before[-n:] if n else [], after[:n]
    equal_n = _compare(eq_b, eq_a)
    baseline = _compare(before, after)
    return {
        "cut": cut.isoformat(),
        "denominator_start": den.isoformat() if den else None,
        "rows": dict(kinds),
        "era_turns": len(era),
        "before_turns": len(before_all), "after_turns": len(after_all),
        "excluded_no_text": {"before": len(before_all) - len(before),
                             "after": len(after_all) - len(after)},
        "text": dict(text_stat), "replay": dict(replay_stat),
        "equal_n": equal_n, "baseline": baseline,
        "moved": _moved(equal_n, baseline),
        "prose": {"equal_n_before": _prose_summary(eq_b), "equal_n_after": _prose_summary(eq_a)},
        "histogram": _histogram(eq_b, eq_a),
        "weekly": _weekly(era),
    }


def _p(value: Optional[float]) -> str:
    return f"{value:.1e}" if value is not None else "n/a"


def _table(arm: dict) -> list[str]:
    lines = ["| Detector | Before | After | Δ pp | Fisher p |", "|---|---|---|---|---|"]
    for d, r in arm["detectors"].items():
        if r["before"] == 0 and r["after"] == 0 and d != "__any__":
            continue
        name = "**any violation**" if d == "__any__" else d
        p = _p(r["p"])
        delta = (r["after_pct"] or 0) - (r["before_pct"] or 0)
        lines.append(f"| {name} | {r['before']} = {r['before_pct']}% | {r['after']} = "
                     f"{r['after_pct']}% | {delta:+.2f} | {p} |")
    return lines


def render(result: dict[str, Any]) -> Outcome:
    eq, base, moved = result["equal_n"], result["baseline"], result["moved"]
    anyr_e, anyr_b = eq["detectors"]["__any__"], base["detectors"]["__any__"]
    rv_e = eq["detectors"]["reply_volume"]
    fell = [d for d, v in moved.items() if v == "fell" and d != "__any__"]
    rose = [d for d, v in moved.items() if v == "rose" and d != "__any__"]
    verdict = (f"total {moved['__any__']} (equal-N {anyr_e['before_pct']}→{anyr_e['after_pct']}%, "
               f"baseline {anyr_b['before_pct']}→{anyr_b['after_pct']}%); "
               f"fell: {', '.join(fell) or 'none'}; rose: {', '.join(rose) or 'none'}")
    ps = result["prose"]
    body = [
        "## Data",
        f"- Rows: {result['rows']}. Denominator since {result['denominator_start']}.",
        f"- Denominator-era turns: {result['era_turns']} ({result['before_turns']} before the cut "
        f"{result['cut']}, {result['after_turns']} after).",
        f"- Transcript text: {result['text']}; hook replay: {result['replay']}.",
        f"- Excluded for want of text (never scored with an older detector): {result['excluded_no_text']}.",
        "",
        f"## Equal-N window (N = {eq['n_before']} per side)",
        f"Before {eq['before_range']} · after {eq['after_range']}",
        "",
        *_table(eq),
        "",
        f"## Baseline window (every re-scorable turn before the cut: {base['n_before']})",
        f"Before {base['before_range']}",
        "",
        *_table(base),
        "",
        f"## Decision (pre-registered: moved only if p < {ALPHA} in BOTH windows, same direction)",
        "",
        "| Detector | Verdict |", "|---|---|",
        *[f"| {'any violation' if d == '__any__' else d} | {v} |" for d, v in moved.items()],
        "",
        "## Reply length (equal-N, prose chars by the hook's own rule)",
        "| | p50 | p75 | p90 | p95 | ≥1000 | ≥1500 | ≥2000 |", "|---|---|---|---|---|---|---|---|",
        *[f"| {k.split('_')[-1]} | {v['p50']} | {v['p75']} | {v['p90']} | {v['p95']} | {v['ge_1000']} | "
          f"{v['ge_1500']} | {v['ge_2000']} |" for k, v in ps.items()],
        "",
        "| Bin | Before | After |", "|---|---|---|",
        *[f"| {h['bin']} | {h['before']} | {h['after']} |" for h in result["histogram"]],
        "",
        "## Weekly context (logged detectors, whole era)",
        "| Week | Turns | any % | reply_volume % |", "|---|---|---|---|",
        *[f"| {w['week']} | {w['turns']} | {w['any_pct']} | {w['reply_volume_pct']} |" for w in result["weekly"]],
        "",
        LIMITS,
    ]
    summary = (f"§COMM before/after (cut {result['cut'][:10]}): reply_volume "
               f"{rv_e['before_pct']}→{rv_e['after_pct']}% equal-N; any violation "
               f"{anyr_e['before_pct']}→{anyr_e['after_pct']}% equal-N (p={_p(anyr_e['p'])}) but "
               f"{anyr_b['before_pct']}→{anyr_b['after_pct']}% vs baseline (p={_p(anyr_b['p'])}). "
               f"Bundle effect of the 09-09 changes, not a proof of cognitive_style alone.")
    return Outcome(verdict=verdict, summary=summary, body="\n".join(body), data=result)


def run(ctx: RunContext) -> Outcome:
    from okuro.db.engine import okuro_home

    home = okuro_home()
    transcripts = Path(ctx.options.get("transcripts_root") or Path.home() / ".claude" / "projects")
    result = before_after(home / "profile-violations.jsonl", home / "profile-hook-rules.json",
                          transcripts, workers=int(ctx.options.get("workers", 8)))
    return render(result)


__all__ = ["CUT", "Turn", "before_after", "bucket", "fisher_two_sided", "load_turns",
           "prose_chars", "render", "replay_hook", "run"]
