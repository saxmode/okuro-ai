# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: THE REVIEW AID (owner decision 13677e0b): what a review gate shows
#          so the owner knows what to check. From a test_batch RESULT alone
#          (+ the Recipe versions and the Module contract, read through a
#          port) it builds: a comparison sheet (inputs × variants), the
#          kind's checklist with measured values per variant, the Module's
#          automatic checks, measured differences between variants per
#          input, time per variant, and a RECOMMENDED option with one-line
#          reasons — labelled a recommendation, never applied. No per-model
#          code: the kind comes from the Made item / Module output, the
#          checks from kinds.CHECKLISTS + Module.quality_checks.
# index: SAME_DIFF | FLAGS | PREFER | variants_of | build | recommend (one
#        version = nothing to compare: what was checked, never a keep) |
#        auto_words | render_markdown | compare_sets | view | combine (every
#        batch of a step in ONE view, grouped by quality) | write_artifact |
#        prepare
# AGENT_HEADER_END -->
"""Build, render and store a review aid."""

from __future__ import annotations

import json
import logging
import re
import statistics
from pathlib import Path
from typing import Any, Optional

from okuro.media.review_aid import kinds as K
from okuro.media.review_aid import measure as M

log = logging.getLogger("okuro.media.review_aid")

#: schema of the aid document (aid.json / job_run.review_aid)
AID_VERSION = 1
#: Made, opened on one item — the same link the job step renders
MADE_URL = "/deliver/produce?view=made&item={id}"
#: below this mean pixel difference (0..255) two variants look the same
SAME_DIFF = {"picture": 1.0, "video": 1.5}
#: soft problems per family: (metric, op, threshold, words). Kind rows
#: override family rows (a depth map may have a large masked sky).
FLAGS: dict[str, list[tuple[str, str, float, str]]] = {
    "picture": [("clipped_pct", ">", 25.0, "large clipped (pure black/white) area")],
    "depth": [("clipped_pct", ">", 45.0, "most of the map is flat/masked"),
              ("range_pct", "<", 10.0, "almost no depth range")],
    "mask": [],
    "video": [("motion", "<", 0.5, "nearly frozen — almost no motion"),
              ("flicker", ">", 3.0, "brightness flickers between frames"),
              ("clipped_pct", ">", 15.0, "overexposed / clipped areas")],
    "audio": [("clipped_pct", ">", 0.1, "clipping"),
              ("silence_pct", ">", 40.0, "mostly silent")],
    "speech": [("clipped_pct", ">", 0.1, "clipping"),
               ("longest_silence_s", ">", 2.0, "a gap longer than 2 s")],
    "3d": [("faces", "<", 1.0, "no faces")],
    "text": [("words", "<", 1.0, "empty answer")],
}
#: what "better" means per kind among variants that passed: (metric, +1 more
#: is better / -1 less is better, words)
PREFER: dict[str, list[tuple[str, int, str]]] = {
    "picture": [("sharpness", 1, "sharper detail"), ("clipped_pct", -1, "less clipping")],
    "depth": [("edge_agree", 1, "depth edges follow the picture's outlines more closely"),
              ("range_pct", 1, "more depth range")],
    "normal": [("edge_agree", 1, "surface edges follow the outlines more closely")],
    "mask": [("edge_agree", 1, "mask edges follow the outlines more closely")],
    "video": [("flicker", -1, "less flicker"), ("clipped_pct", -1, "less overexposure"),
              ("motion", 1, "more motion")],
    "speech": [("silence_pct", -1, "fewer gaps"), ("clipped_pct", -1, "less clipping")],
    "music": [("clipped_pct", -1, "less clipping")],
    "audio": [("clipped_pct", -1, "less clipping"), ("silence_pct", -1, "less silence")],
    "3d": [("faces", 1, "more surface detail")],
    "text": [],
}
#: plain names of the metrics in the tables
METRIC_WORDS = {
    "edge_strength": "edge strength", "sharpness": "sharpness",
    "edge_agree": "edge agreement with input %",
    "range_pct": "tonal range %", "clipped_pct": "clipped %", "motion": "motion",
    "flicker": "flicker", "duration_s": "length s", "rms_db": "loudness dBFS",
    "silence_pct": "silence %", "longest_silence_s": "longest gap s", "faces": "faces",
    "words": "words", "mean_diff": "mean pixel diff", "same_pct": "same text %",
}
KIND_WORDS = {"picture": "picture", "depth": "depth map", "normal": "normal map",
              "mask": "mask", "video": "video clip", "speech": "speech", "music": "music",
              "audio": "sound", "3d": "3D object", "text": "text"}


def variants_of(result: Optional[dict]) -> list[tuple[str, int]]:
    """(Recipe id, version) pairs with results, in order — "variant K" is the
    K-th. The SAME rule as orchestrator.job_step.tested_variants (a test pins
    the two agree); repeated here so media never imports the orchestrator."""
    pairs = {(str(r.get("recipe_id")), int(r.get("version")))
             for r in (result or {}).get("results") or []
             if r.get("recipe_id") and isinstance(r.get("version"), int)}
    return sorted(pairs)


def _default_checks(kind: str) -> list[str]:
    """The Module defaults by output kind when the Module row is unreadable."""
    try:
        from okuro.ai_models.recipes import DEFAULT_CHECKS
    except Exception:  # noqa: BLE001
        return []
    key = {"picture": "image", "speech": "audio", "music": "audio"}.get(kind, kind)
    return list(DEFAULT_CHECKS.get(key, []))


def _input_key(row: dict) -> tuple:
    # an input is also the format it was asked at: the same words and seed at 3 s
    # and at 18 s are two inputs, never one cell overwritten by the other
    return (str(row.get("image") or ""), str(row.get("words") or ""), row.get("seed"),
            json.dumps(row.get("format") or {}, sort_keys=True))


def _mean(vals: list) -> Optional[float]:
    nums = [float(v) for v in vals if isinstance(v, (int, float)) and not isinstance(v, bool)]
    return round(statistics.fmean(nums), 2) if nums else None


def _median(vals: list) -> Optional[float]:
    nums = [float(v) for v in vals if isinstance(v, (int, float))]
    return round(statistics.median(nums), 2) if nums else None


def _max(vals: list) -> Optional[float]:
    nums = [float(v) for v in vals if isinstance(v, (int, float))]
    return round(max(nums), 2) if nums else None


def _settings_diff(recipes: list[Optional[dict]], quality: str) -> list[str]:
    """Per variant, the settings that differ between the variants (one line
    each); a different Recipe id / model is named first."""
    sets = [((r or {}).get("settings") or {}).get(quality) or {} for r in recipes]
    keys = sorted({k for s in sets for k in s})
    differing = [k for k in keys if len({json.dumps(s.get(k), sort_keys=True)
                                         for s in sets}) > 1]
    ids = [str((r or {}).get("id") or "") for r in recipes]
    out = []
    for r, s, rid in zip(recipes, sets, ids):
        parts = [f"{k}={s.get(k)}" for k in differing]
        if len(set(ids)) > 1:
            parts.insert(0, rid)
        out.append(", ".join(parts) or ("same settings" if r else "Recipe not readable"))
    return out


def build(result: dict, *, port, work_dir: Path, title: str = "") -> dict:
    """The aid document for one test batch result. Writes the sheet PNG(s)
    into ``work_dir`` and returns a JSON-safe dict (sheet paths included).
    A lever SWEEP batch (levers W2) gets the effect-strip aid instead."""
    from okuro.media.review_aid import effect as E

    if E.is_sweep(result):
        return E.build(result, port=port, work_dir=work_dir, title=title)
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    rids = sorted({rid for rid, _ in variants_of(result)})
    if len(rids) > 1:
        return _build_per_recipe(result, rids, port=port, work_dir=work_dir, title=title)
    variants = variants_of(result)
    results = list(result.get("results") or [])
    failed = list(result.get("failed") or [])
    vindex = {p: k for k, p in enumerate(variants, 1)}

    # inputs, in first-seen order over results and failures
    inputs: list[dict] = []
    ikey: dict[tuple, int] = {}
    for r in results + failed:
        key = _input_key(r)
        if key not in ikey:
            ikey[key] = len(inputs)
            inputs.append({"image": r.get("image") or None, "words": r.get("words") or "",
                           "seed": r.get("seed"),
                           "format": dict(r["format"]) if r.get("format") else None})

    # the Module contract + Recipe versions
    recipes = [port.recipe(rid, v) for rid, v in variants]
    module_id = next((str(r.get("module")) for r in recipes if r and r.get("module")),
                     variants[0][0].split("/", 1)[0] if variants else "")
    module = (port.module(module_id) if module_id else None) or {}
    out_type = str((module.get("output") or {}).get("type") or "")
    # what each input was asked for, in words (media/run_format, the one reader)
    from okuro.media import run_format

    for inp in inputs:
        inp["format_label"] = run_format.values_label(inp.get("format"), module)
    quality = next((str(r.get("quality")) for r in results + failed if r.get("quality")),
                   "quick")

    # the cells: one per (input, variant) — every output asset measured
    first_item = None
    cells: dict[tuple[int, int], dict] = {}
    for r in results:
        k = vindex.get((str(r.get("recipe_id")), r.get("version")))
        i = ikey[_input_key(r)]
        aid = (r.get("asset_ids") or [None])[0]
        item = port.item(aid) if aid else None
        first_item = first_item or item
        cells[(i, k)] = {"asset_id": aid, "item": item or {}, "all_assets": r.get("asset_ids") or [],
                         "executed": r.get("executed") or {}, "at": (item or {}).get("made_at")}
    kind = K.kind_of(first_item, out_type)
    fam = K.FAMILY.get(kind, "picture")
    for r in failed:
        k = vindex.get((str(r.get("recipe_id")), r.get("version")))
        i = ikey[_input_key(r)]
        if k is not None:
            cells.setdefault((i, k), {"failed": str(r.get("error") or "failed")[:200]})

    checks = list(module.get("quality_checks") or _default_checks(kind))
    input_files: dict[int, Optional[Path]] = {}
    for i, inp in enumerate(inputs):
        input_files[i] = port.file(inp["image"]) if inp["image"] else None
    files: dict[tuple[int, int], Optional[Path]] = {}
    for (i, k), c in cells.items():
        if c.get("failed"):
            continue
        f = port.file(c["asset_id"]) if c.get("asset_id") else None
        files[(i, k)] = f
        c["metrics"] = M.measure(fam, f, input_files.get(i) if fam == "picture" else None)
        c["checks"] = M.auto_checks(checks, fam, c["metrics"])
        c["wall_s"] = (c["item"] or {}).get("wall_s")
        c["mismatch"] = [m for e in c["executed"].values() for m in (e.get("mismatch") or [])]

    # times: the warm-up runs (model load, reload) are not a variant's speed —
    # measure.warm_up_runs, the same rule as the lever sweep's cost
    timed = [key for key, c in cells.items() if not c.get("failed")]
    warm = {timed[n] for n in M.warm_up_runs([{"wall_s": cells[key].get("wall_s"),
                                                "at": cells[key].get("at")} for key in timed])}
    for key in warm:
        cells[key]["warm_up"] = True

    # differences between variants, per input
    pairs: list[dict] = []
    for i in range(len(inputs)):
        for a in range(1, len(variants) + 1):
            for b in range(a + 1, len(variants) + 1):
                ca, cb = cells.get((i, a)), cells.get((i, b))
                if not ca or not cb or ca.get("failed") or cb.get("failed"):
                    continue
                d = M.pair(fam, files.get((i, a)), files.get((i, b)),
                           ca.get("metrics") or {}, cb.get("metrics") or {})
                pairs.append({"input": i, "a": a, "b": b, **d})

    # per-variant roll-up
    vrows: list[dict] = []
    diffs = _settings_diff(recipes, quality)
    for k, (rid, ver) in enumerate(variants, 1):
        mine = [cells.get((i, k)) or {} for i in range(len(inputs))]
        ok = [c for c in mine if c and not c.get("failed")]
        metrics: dict[str, Optional[float]] = {}
        keys = {m for c in ok for m in (c.get("metrics") or {}) if m != "error"}
        for m in sorted(keys):
            val = _mean([(c.get("metrics") or {}).get(m) for c in ok])
            if val is not None:
                metrics[m] = val
        auto_fail = [f"{ch['name']}: {ch['detail']}" for c in ok for ch in c.get("checks") or []
                     if ch.get("ok") is False]
        flags = []
        for m, op, thr, words in FLAGS.get(kind, FLAGS.get(fam, [])):
            vals = [(c.get("metrics") or {}).get(m) for c in ok]
            hit = [v for v in vals if isinstance(v, (int, float))
                   and (v > thr if op == ">" else v < thr)]
            if hit:
                flags.append(f"{words} ({len(hit)} of {len(ok)})")
        vrows.append({
            "k": k, "recipe_id": rid, "version": ver, "settings": diffs[k - 1],
            "runs": len([c for c in mine if c]), "failed": len([c for c in mine if c.get("failed")]),
            "time_s": _median([c.get("wall_s") for c in ok if not c.get("warm_up")]),
            "time_max_s": _max([c.get("wall_s") for c in ok]),
            "metrics": metrics, "auto_fail": auto_fail, "flags": flags,
            "mismatch": sorted({m for c in ok for m in c.get("mismatch") or []}),
            "made": [a for c in ok for a in c.get("all_assets") or []],
        })

    # the checklist with measured values per variant
    rows = []
    for row in K.checklist(kind):
        vals = {}
        if row.get("metric"):
            vals = {str(v["k"]): v["metrics"].get(row["metric"]) for v in vrows}
        rows.append({**row, "values": vals})

    weaknesses = []
    for r in recipes:
        for w in (r or {}).get("weaknesses") or []:
            t = w.get("text") if isinstance(w, dict) else str(w)
            if t and t not in weaknesses:
                weaknesses.append(t)

    doc: dict[str, Any] = {
        "aid_version": AID_VERSION, "batch": result.get("batch"), "kind": kind, "family": fam,
        "kind_words": KIND_WORDS.get(kind, kind), "module": module_id,
        "judge": module.get("judge") or "", "quality": quality,
        "module_checks": checks,
        "inputs": [{"n": i + 1, **inp} for i, inp in enumerate(inputs)],
        "variants": vrows,
        "cells": [{"input": i, "k": k, **{x: c.get(x) for x in
                                         ("asset_id", "failed", "metrics", "checks", "wall_s")}}
                  for (i, k), c in sorted(cells.items(), key=lambda t: (t[0][0], t[0][1] or 0))],
        "pairs": pairs, "checklist": rows, "weaknesses": weaknesses[:8],
    }
    doc["recommendation"] = recommend(doc)
    doc["sheets"] = [str(p) for p in _sheets(doc, cells, files, input_files, work_dir,
                                             title=title)]
    (work_dir / "aid.json").write_text(json.dumps(doc, indent=1, default=str))
    return doc


def _only(result: dict, rid: str) -> dict:
    keep = [r for r in result.get("results") or [] if str(r.get("recipe_id")) == rid]
    lost = [r for r in result.get("failed") or [] if str(r.get("recipe_id")) == rid]
    return {**result, "results": keep, "failed": lost}


#: What a Recipe section says instead of a recommendation when the batch ran
#: ONE version of it: there is nothing to compare it with.
_NOTHING_TO_COMPARE = "one version of this Recipe — nothing to compare it with; judge it yourself"


def _build_per_recipe(result: dict, rids: list[str], *, port, work_dir: Path,
                      title: str = "") -> dict:
    """A batch that tested SEVERAL Recipes (e.g. Draw and Edit of one model):
    one section per Recipe — its own Module checks, checklist and sheet. A
    recommendation compares only versions of the SAME Recipe; a Recipe with
    one version gets none (go-live per Recipe, owner 2026-10-15: Recipes of
    different Modules are never ranked against each other)."""
    groups = []
    for rid in rids:
        g = build(_only(result, rid), port=port, work_dir=work_dir / re.sub(
            r"[^a-z0-9]+", "-", rid.lower()).strip("-"), title=f"{rid} — {title}".rstrip(" —"))
        g["recipe_id"] = rid
        rec = g.get("recommendation") or {}
        if len(g.get("variants") or []) == 1 and rec.get("action") == "keep":
            g["recommendation"] = {
                "action": "none", "variant": None, "problem": "",
                "reasons": [r for r in rec.get("reasons") or []
                            if not r.startswith("Variant 1 is the only one")]}
        groups.append(g)
    first = groups[0]
    doc: dict[str, Any] = {
        "aid_version": AID_VERSION, "mode": "per_recipe", "batch": result.get("batch"),
        "kind": first.get("kind"), "family": first.get("family"),
        "kind_words": first.get("kind_words"), "quality": first.get("quality"),
        "groups": groups, "variants": [],
        "recommendation": {"action": "none", "variant": None, "problem": "groups",
                           "reasons": ["Each Recipe is judged on its own — Recipes of "
                                       "different Modules are never ranked against each other."]},
        "sheets": [s for g in groups for s in g.get("sheets") or []],
    }
    (work_dir / "aid.json").write_text(json.dumps(doc, indent=1, default=str))
    return doc


def recommend(doc: dict) -> dict:
    """Which variant to keep, or ``fix: <problem>`` — with one-line reasons.

    Rules, in order: (1) a variant with a failed run, a failed automatic
    check or a run that did not execute as pinned is out; (2) none left ->
    fix, naming the most common problem; (3) if every remaining pair looks
    the same (mean pixel diff under SAME_DIFF) -> the fastest; (4) else the
    best score on the kind's PREFER metrics (rank per metric, minus one per
    soft flag); a tie goes to the fastest. Never applied — the owner decides.
    """
    kind, fam = doc.get("kind", ""), doc.get("family", "")
    vs = doc.get("variants") or []
    if not vs:
        return {"action": "fix", "variant": None, "problem": "no run produced a result",
                "reasons": ["Every run failed — nothing to compare."]}
    out_ = {}
    for v in vs:
        why = []
        if v["failed"]:
            why.append(f"{v['failed']} of {v['runs']} run(s) failed")
        if v["auto_fail"]:
            why.append(f"automatic check failed — {v['auto_fail'][0]}")
        if v.get("mismatch"):
            why.append(f"did not run as pinned ({', '.join(map(str, v['mismatch']))})")
        if why:
            out_[v["k"]] = why
    ok = [v for v in vs if v["k"] not in out_]
    reasons: list[str] = []
    for k, why in out_.items():
        reasons.append(f"Variant {k} is out: {why[0]}.")
    if not ok:
        problems = [w for why in out_.values() for w in why]
        top = max(set(problems), key=problems.count) if problems else "no usable result"
        return {"action": "fix", "variant": None, "problem": top,
                "reasons": reasons + ["No variant passed — the next round should fix this."]}

    def t(v):
        return v["time_s"] if isinstance(v.get("time_s"), (int, float)) else float("inf")

    if len(vs) == 1:
        # ONE version: nothing to compare it with, and the automatic checks
        # are file checks — never a "keep" (MEASURED task-20261016-092045:
        # "keep variant 1 — the only one without a failure" on decode / not
        # blank, while the judge rejected 2 of 22 results).
        return _nothing_to_compare(doc, vs[0])
    if len(ok) == 1:
        v = ok[0]
        reasons.insert(0, f"Variant {v['k']} is the only one without a failure.")
        return _keep(v, reasons, vs)

    same_thr = SAME_DIFF.get(fam)
    ok_ids = {v["k"] for v in ok}
    per_pair: dict[tuple[int, int], list[float]] = {}
    for p in doc.get("pairs") or []:
        if p["a"] in ok_ids and p["b"] in ok_ids and isinstance(p.get("mean_diff"), (int, float)):
            per_pair.setdefault((p["a"], p["b"]), []).append(float(p["mean_diff"]))
    avg = {ab: statistics.fmean(x) for ab, x in per_pair.items()}
    n_ok = len(ok)
    if same_thr is not None and len(avg) == n_ok * (n_ok - 1) // 2 and avg \
            and all(x < same_thr for x in avg.values()):
        v = min(ok, key=t)
        top = round(max(avg.values()), 2)
        reasons.insert(0, f"The variants look practically the same: the largest average "
                          f"pixel difference between two variants is {top} of 255 "
                          f"(below {same_thr}) — so the fastest one is suggested.")
        return _keep(v, reasons, vs)

    # A soft flag is an OBSERVED problem and costs 1; the kind's PREFER
    # measures are preferences and share 1 between them — so one flag always
    # outweighs every preference.
    prefs = PREFER.get(kind) or PREFER.get(fam) or []
    score = {v["k"]: -float(len(v["flags"])) for v in ok}
    used: list[tuple[str, int, str]] = []
    ranks: dict[int, float] = {v["k"]: 0.0 for v in ok}
    for metric, sign, words in prefs:
        vals = {v["k"]: v["metrics"].get(metric) for v in ok}
        if not all(isinstance(x, (int, float)) for x in vals.values()):
            continue
        if not _separates(list(vals.values())):
            continue
        used.append((metric, sign, words))
        order = sorted(vals, key=lambda k: sign * vals[k])   # worst .. best
        for rank, k in enumerate(order):
            ranks[k] += rank / (len(order) - 1)
    for k in score:
        score[k] += ranks[k] / max(1, len(used))
    best_score = max(score.values())
    tied = [v for v in ok if abs(score[v["k"]] - best_score) < 1e-9]
    v = min(tied, key=t)
    for metric, sign, words in used:
        vals = {x["k"]: x["metrics"].get(metric) for x in ok}
        others = " / ".join(f"V{k} {vals[k]}" for k in sorted(vals) if k != v["k"])
        best_k = (max if sign > 0 else min)(vals, key=lambda k: vals[k])
        if best_k == v["k"]:
            reasons.append(f"{words[:1].upper() + words[1:]}: "
                           f"{METRIC_WORDS.get(metric, metric)} {vals[v['k']]} vs {others}.")
    flagged = [x for x in ok if x["flags"] and x is not v]
    for x in flagged[:2]:
        reasons.append(f"Variant {x['k']}: {'; '.join(x['flags'])}.")
    if len(tied) > 1:
        reasons.append(f"Tied with variant(s) {', '.join(str(x['k']) for x in tied if x is not v)}"
                       f" on the measurements — the faster one wins.")
    if not used:
        reasons.append("No measurement separates the variants — pick by eye; "
                       "the fastest is suggested.")
    return _keep(v, reasons, vs)


def auto_words(names: list[str], family: Optional[str] = None) -> list[str]:
    """The automatic checks that RUN, in the owner's words ("the file
    opens", …): a Module check okuro cannot measure (no rule in
    kinds.AUTO_CHECKS, or not for this ``family``) is not named — saying it
    was checked would be a claim without its evidence."""
    out = []
    for n in names or []:
        fams, words = K.AUTO_CHECKS.get(str(n)) or ((), "")
        if words and (family is None or family in fams) and words not in out:
            out.append(words)
    return out


def _nothing_to_compare(doc: dict, v: dict) -> dict:
    """One version that passed: what was checked, said plainly — no suggestion."""
    words = auto_words(doc.get("module_checks") or [], doc.get("family"))
    reasons = ["One version — nothing to compare it with."]
    reasons.append(("Checked automatically on every result: " + ", ".join(words) + ". "
                    if words else "No automatic check applies to this kind. ")
                   + "Nothing else is checked automatically — judge the results yourself.")
    if v.get("flags"):
        reasons.append(f"Look closely: {'; '.join(v['flags'])}.")
    if isinstance(v.get("time_s"), (int, float)):
        reasons.append(f"Time per run (median): {v['time_s']:g} s.")
    return {"action": "none", "variant": None, "problem": "", "reasons": reasons[:6]}


def _separates(vals: list[float]) -> bool:
    """Whether a measurement really differs between variants: the spread is
    above 3 % of its size and above 0.5 — below that it is noise, and a
    recommendation must not rest on noise."""
    lo, hi = min(vals), max(vals)
    size = statistics.fmean(abs(x) for x in vals)
    return (hi - lo) > max(0.5, 0.03 * size)


def _keep(v: dict, reasons: list[str], vs: list[dict]) -> dict:
    if v.get("flags"):
        reasons.append(f"Look closely at variant {v['k']} too: {'; '.join(v['flags'])}.")
    times = [f"V{x['k']} {x['time_s']:g} s" for x in vs if isinstance(x.get("time_s"), (int, float))]
    if times:
        reasons.append("Time per run (median): " + " · ".join(times) + ".")
    slow = [x for x in vs if isinstance(x.get("time_max_s"), (int, float))
            and isinstance(x.get("time_s"), (int, float)) and x["time_s"] > 0
            and x["time_max_s"] > 3 * x["time_s"]]
    for x in slow[:1]:
        reasons.append(f"One V{x['k']} run took {x['time_max_s']:g} s — a model load (warm-up "
                       f"run), so it is not counted as V{x['k']}'s speed.")
    return {"action": "keep", "variant": v["k"], "problem": "",
            "settings": v.get("settings") or "", "reasons": reasons[:6]}


def headline(rec: dict) -> str:
    if rec.get("action") == "keep":
        s = f" ({rec['settings']})" if rec.get("settings") else ""
        return f"keep variant {rec['variant']}{s}"
    if rec.get("action") == "none":
        return _NOTHING_TO_COMPARE if rec.get("problem") != "groups" else \
            "each Recipe is judged on its own"
    return f"fix: {rec.get('problem') or 'see the reasons'}"


# ---- the sheet ---------------------------------------------------------------

#: the short form of a metric under a sheet cell
_CAPTION = {"edge_agree": "edge-agree {}%", "edge_strength": "edges {}",
            "clipped_pct": "clipped {}%", "duration_s": "{} s long", "motion": "motion {}",
            "flicker": "flicker {}", "rms_db": "{} dBFS", "silence_pct": "silence {}%",
            "faces": "{} faces", "words": "{} words"}


def _caption(c: dict, fam: str) -> str:
    if c.get("failed"):
        return "FAILED"
    m = c.get("metrics") or {}
    if m.get("error"):
        return f"unreadable: {m['error'][:40]}"
    parts = []
    if isinstance(c.get("wall_s"), (int, float)):
        parts.append(f"{c['wall_s']:.0f} s")
    keys = {"picture": ("edge_agree", "edge_strength", "clipped_pct"),
            "video": ("duration_s", "motion", "flicker"),
            "audio": ("duration_s", "rms_db", "silence_pct"),
            "3d": ("faces",), "text": ("words",)}.get(fam, ())
    for k in keys:
        if isinstance(m.get(k), (int, float)):
            parts.append(_CAPTION.get(k, k + " {}").format(f"{m[k]:g}"))
    bad = [ch["name"] for ch in c.get("checks") or [] if ch.get("ok") is False]
    if bad:
        parts.append("✗ " + ",".join(bad))
    return " · ".join(parts[:4])


def _sheets(doc: dict, cells: dict, files: dict, input_files: dict, work_dir: Path,
            *, title: str = "") -> list[Path]:
    from okuro.media.review_aid import sheets as S

    fam = doc["family"]
    nvar = len(doc["variants"])
    rec = doc["recommendation"]
    hl = rec.get("variant") if rec.get("action") == "keep" else None
    heads = [f"V{v['k']} · {v['settings']}" for v in doc["variants"]]
    rows = []
    try:
        for i, inp in enumerate(doc["inputs"]):
            row: dict = {"label": f"input {i + 1}: " + (inp.get("words") or "")[:90]
                         + (f" · {inp['format_label']}" if inp.get("format_label") else ""),
                         "cells": [], "captions": []}
            if input_files.get(i) is not None:
                try:
                    row["input"] = S.picture_cell(input_files[i])
                except Exception:  # noqa: BLE001
                    row["input"] = S.label_cell("input unreadable")
            for k in range(1, nvar + 1):
                c = cells.get((i, k)) or {}
                f = files.get((i, k))
                row["captions"].append(_caption(c, fam))
                row["cells"].append(_cell(fam, c, f, work_dir, i, k, S))
            rows.append(row)
        wide = fam == "video"
        return S.grid(rows, heads, work_dir / "sheet.png",
                      title=title or f"{doc['kind_words']} — inputs × variants",
                      cell_w=S.VIDEO_W if wide else S.CELL,
                      cell_h=S.VIDEO_H if wide else S.CELL, highlight=hl)
    except ImportError as exc:                       # Pillow / numpy missing
        log.warning("review aid: no sheet (%s)", exc)
        return []


def _cell(fam: str, c: dict, f: Optional[Path], work_dir: Path, i: int, k: int, S):
    if c.get("failed"):
        return S.label_cell("FAILED: " + c["failed"])
    if f is None or (c.get("metrics") or {}).get("error"):
        return S.label_cell("no readable result")
    return S.result_cell(fam, f, work_dir=work_dir, tag=f"{i}-{k}", metrics=c.get("metrics"))


# ---- the owner's document ----------------------------------------------------

def _fmt(v) -> str:
    return "—" if v is None else (f"{v:g}" if isinstance(v, float) else str(v))


def render_markdown(doc: dict, *, image_refs: Optional[list[str]] = None,
                    done_line: str = "") -> str:
    """The body. ``image_refs`` = one markdown target per sheet (an
    ``image:N`` placeholder or a served URL)."""
    if doc.get("mode") == "sweep":
        from okuro.media.review_aid import effect as E

        return E.render_markdown(doc, image_refs=image_refs, done_line=done_line)
    if doc.get("mode") == "per_recipe":
        return _render_per_recipe(doc, image_refs=image_refs, done_line=done_line)
    vs = doc["variants"]
    rec = doc["recommendation"]
    vh = " | ".join(f"V{v['k']}" for v in vs)
    sep = "|".join(["---"] * (len(vs)))
    if rec.get("action") == "none":
        out = [f"**Nothing to rank: {headline(rec)}.**", ""]
    else:
        out = [f"**Recommendation (automatic — not applied, you decide): {headline(rec)}**", ""]
    out += [f"- {r}" for r in rec.get("reasons") or []]
    if done_line:
        out += ["", done_line]
    for n, ref in enumerate(image_refs or [], 1):
        out += ["", f"![{doc['kind_words']}: inputs × variants ({n})]({ref})"]
    out += ["", "## The variants", "",
            "| variant | Recipe | what differs | runs | failed | time per run |",
            "|---|---|---|---|---|---|"]
    for v in vs:
        out.append(f"| **V{v['k']}**{' ★' if rec.get('variant') == v['k'] else ''} | "
                   f"`{v['recipe_id']}` v{v['version']} | {v['settings']} | {v['runs']} | "
                   f"{v['failed']} | {_fmt(v['time_s'])} s |")
    out += ["", f"## What to check — {doc['kind_words']}", "",
            f"| check | where to look | measured | {vh} |", f"|---|---|---|{sep}|"]
    for row in doc["checklist"]:
        vals = " | ".join(_fmt(row["values"].get(str(v["k"]))) for v in vs) if row["values"] \
            else " | ".join("👁" for _ in vs)
        out.append(f"| {row['check']} | {row['look']} | "
                   f"{METRIC_WORDS.get(row['metric'], row['metric']) or 'by eye'} | {vals} |")
    if doc.get("module_checks"):
        out += ["", f"## Automatic checks (Module `{doc['module']}`)", "",
                f"| check | {vh} |", f"|---|{sep}|"]
        for name in doc["module_checks"]:
            cols = []
            for v in vs:
                res = [ch for c in doc["cells"] if c["k"] == v["k"]
                       for ch in (c.get("checks") or []) if ch["name"] == name]
                if not res:
                    cols.append("—")
                elif any(ch["ok"] is False for ch in res):
                    cols.append(f"✗ {sum(ch['ok'] is False for ch in res)} of {len(res)}")
                elif all(ch["ok"] is None for ch in res):
                    cols.append("n/a")
                else:
                    cols.append(f"✓ {len(res)}")
            out.append(f"| {name} | {' | '.join(cols)} |")
    if doc.get("pairs"):
        keys = [k for k in ("mean_diff", "same_pct", "duration_s_delta", "rms_db_delta",
                            "faces_delta", "words_delta")
                if any(k in p for p in doc["pairs"])]
        out += ["", "## Measured differences between variants (per input)", "",
                "| input | pair | " + " | ".join(METRIC_WORDS.get(k, k.replace("_", " "))
                                                 for k in keys) + " |",
                "|---|---|" + "|".join("---" for _ in keys) + "|"]
        for p in doc["pairs"]:
            out.append(f"| {p['input'] + 1} | V{p['a']} ↔ V{p['b']} | "
                       + " | ".join(_fmt(p.get(k)) for k in keys) + " |")
    out += ["", "## Results in Made", ""]
    for v in vs:
        links = ", ".join(f"[{n}]({MADE_URL.format(id=a)})" for n, a in enumerate(v["made"], 1))
        out.append(f"- **V{v['k']}** = `{v['recipe_id']}` v{v['version']}: {links or 'none'}")
    if doc.get("weaknesses"):
        out += ["", "## Known weaknesses of this Recipe — look for them", ""]
        out += [f"- {w}" for w in doc["weaknesses"]]
    out += ["", "_Measured from the files; the recommendation is a rule over these numbers "
                "(failures out → same-looking → fastest; else the kind's measures), "
                "not a judgement of taste._"]
    return "\n".join(out)


def _render_per_recipe(doc: dict, *, image_refs: Optional[list[str]] = None,
                       done_line: str = "") -> str:
    """One section per Recipe, each with its own sheet, checks and Module;
    the section's headings one level down."""
    out = [f"**{doc['recommendation']['reasons'][0]}**"]
    if done_line:
        out += ["", done_line]
    refs = list(image_refs or [])
    for g in doc["groups"]:
        n = len(g.get("sheets") or [])
        mine, refs = refs[:n], refs[n:]
        ver = ", ".join(f"v{v['version']}" for v in g.get("variants") or [])
        body = render_markdown(g, image_refs=mine)
        body = "\n".join(("#" + line) if line.startswith("## ") else line
                         for line in body.split("\n"))
        out += ["", f"## {g['recipe_id']} {ver} — Module `{g.get('module') or '?'}`", "", body]
    return "\n".join(out)


def _compare(inputs: list[dict], cells: list[dict]) -> dict:
    """The REAL assets behind the sheet, for the compare lightbox: every input
    (``image`` = its asset id, or None for a words-only input) and every
    (input, variant) cell with the asset it made or why it failed. Inputs are
    0-based in ``cells``; variants are 1-based like everywhere else."""
    return {
        "inputs": [{"n": i + 1, "image": inp.get("image") or None,
                    "words": str(inp.get("words") or "")[:200],
                    # what the input was asked at, in words (None = the default)
                    "format_label": inp.get("format_label")}
                   for i, inp in enumerate(inputs)],
        "cells": [{"input": c["input"], "k": c["k"], "asset_id": c.get("asset_id") or None,
                   "failed": c.get("failed") or None}
                  for c in cells if c.get("k") is not None],
    }


def _module_of(variants) -> Optional[dict]:
    """The Module row of a batch's first Recipe (recipe id ``<module>/<model>``) —
    read-only, for the words of a format; None when the store cannot say."""
    first = next(iter(variants), None)
    try:
        from okuro.ai_models import recipes as R

        return R.get_module(str(first[0]).split("/", 1)[0]) if first else None
    except Exception as exc:  # noqa: BLE001 — a label never breaks the view
        log.debug("review aid: no Module row for the format words: %s", exc)
        return None


def compare_sets(result: Optional[dict]) -> dict:
    """The same compare payload as :func:`view` carries, straight from a
    test_batch RESULT — for a gate whose aid was stored before the view had
    it (read-only; same input order and variant numbering as :func:`build`)."""
    vindex = {p: k for k, p in enumerate(variants_of(result), 1)}
    inputs: list[dict] = []
    ikey: dict[tuple, int] = {}
    cells: dict[tuple[int, int], dict] = {}
    results = list((result or {}).get("results") or [])
    failed = list((result or {}).get("failed") or [])
    from okuro.media import run_format

    module = _module_of(vindex)
    for r in results + failed:
        key = _input_key(r)
        if key not in ikey:
            ikey[key] = len(inputs)
            inputs.append({"image": r.get("image") or None, "words": r.get("words") or "",
                           "format_label": run_format.values_label(r.get("format"), module)})
    for r in results:
        k = vindex.get((str(r.get("recipe_id")), r.get("version")))
        if k is not None:
            cells[(ikey[_input_key(r)], k)] = {
                "asset_id": (r.get("asset_ids") or [None])[0]}
    for r in failed:
        k = vindex.get((str(r.get("recipe_id")), r.get("version")))
        if k is not None:
            cells.setdefault((ikey[_input_key(r)], k),
                             {"failed": str(r.get("error") or "failed")[:200]})
    return _compare(inputs, [{"input": i, "k": k, **c}
                             for (i, k), c in sorted(cells.items())])


def view(doc: dict, image_urls: list[str]) -> dict:
    """The compact form a review gate carries (job_run.review_aid)."""
    if doc.get("mode") == "sweep":
        from okuro.media.review_aid import effect as E

        return E.view(doc, image_urls)
    if doc.get("mode") == "per_recipe":
        urls, groups = list(image_urls), []
        for g in doc["groups"]:
            n = len(g.get("sheets") or [])
            groups.append({**view(g, urls[:n]), "recipe_id": g["recipe_id"],
                           "module": g.get("module") or ""})
            urls = urls[n:]
        return {"aid_version": AID_VERSION, "mode": "per_recipe", "kind": doc["kind"],
                "kind_words": doc["kind_words"], "groups": groups,
                "recommendation": {**doc["recommendation"],
                                   "headline": headline(doc["recommendation"])},
                "images": [i for g in groups for i in g["images"]], "variants": [],
                "checks": [], "auto": [], "inputs": [], "cells": []}
    vs = doc["variants"]
    return {
        **_compare(doc.get("inputs") or [], doc.get("cells") or []),
        "aid_version": AID_VERSION, "kind": doc["kind"], "kind_words": doc["kind_words"],
        "quality": doc.get("quality") or "",
        "recommendation": {**doc["recommendation"], "headline": headline(doc["recommendation"])},
        "images": [{"url": u, "caption": f"{doc['kind_words']}: inputs × variants"}
                   for u in image_urls],
        "variants": [{"k": v["k"], "recipe_id": v["recipe_id"], "version": v["version"],
                      "settings": v["settings"], "time_s": v["time_s"], "failed": v["failed"],
                      "runs": v["runs"], "flags": v["flags"][:3]} for v in vs],
        "checks": [{"check": r["check"], "look": r["look"],
                    "metric": METRIC_WORDS.get(r["metric"], r["metric"]),
                    "values": r["values"]} for r in doc["checklist"]],
        "auto": [{"name": n, "failed": sum(1 for c in doc["cells"] for ch in c.get("checks") or []
                                           if ch["name"] == n and ch["ok"] is False)}
                 for n in doc.get("module_checks") or []],
    }


#: the order a step's test batches are shown in; another quality comes after
QUALITY_ORDER = ("quick", "best")


def _flat(aid: dict) -> list[dict]:
    """A per-Recipe sheet's sections, each a sheet of its own."""
    if aid.get("mode") == "per_recipe":
        return [g for g in aid.get("groups") or [] if isinstance(g, dict)]
    return [aid]


def combine(entries: list[dict]) -> dict:
    """ONE view over every test batch a step ran — the owner judges Quick and
    Best side by side (MEASURED task-20261016-092045: the go-live question
    showed the Best sheet only). ``entries`` = ``[{"quality", "part_id",
    "aid": a view}]``. Per input one row (the n-th run of the same picture
    + words in each sheet is the same input — the batches run the same items);
    the columns are each sheet's variants, Quick first, then Best. Each
    sheet's own suggestion compares variants inside ONE quality and stays a
    reason; across qualities nothing is ranked (action ``none``)."""
    def order(e):
        q = str(e.get("quality") or "")
        return QUALITY_ORDER.index(q) if q in QUALITY_ORDER else len(QUALITY_ORDER)

    entries = sorted(entries, key=order)
    inputs: list[dict] = []
    ikey: dict[tuple, int] = {}
    variants, cells, images, reasons, qualities = [], [], [], [], []
    checks: dict[str, dict] = {}
    auto: dict[str, int] = {}
    first: dict = {}
    for e in entries:
        q = str(e.get("quality") or "")
        label = q.capitalize() if q else f"Step {e.get('part_id') or '?'}"
        for sheet in _flat(e.get("aid") or {}):
            first = first or sheet
            imap: dict[int, int] = {}
            nth: dict[tuple, int] = {}
            for i, inp in enumerate(sheet.get("inputs") or []):
                # the n-th run of the same picture + words (another seed) is
                # its own row, next to the other quality's n-th run of them
                base = (inp.get("image") or None, str(inp.get("words") or ""),
                        inp.get("format_label") or None)
                nth[base] = nth.get(base, 0) + 1
                key = (*base, nth[base])
                if key not in ikey:
                    ikey[key] = len(inputs)
                    inputs.append({"n": len(inputs) + 1, "image": base[0], "words": base[1],
                                   "format_label": base[2]})
                imap[int(inp.get("n") or i + 1) - 1] = ikey[key]
            kmap: dict[int, int] = {}
            for v in sheet.get("variants") or []:
                kmap[int(v["k"])] = len(variants) + 1
                s = str(v.get("settings") or "")
                variants.append({**v, "k": kmap[int(v["k"])], "quality": q,
                                 "part_id": e.get("part_id") or "",
                                 "settings": label if s in ("", "same settings")
                                 else f"{label} · {s}"})
            for c in sheet.get("cells") or []:
                k, i = kmap.get(int(c.get("k") or 0)), imap.get(int(c.get("input") or 0))
                if k is not None and i is not None:
                    cells.append({**c, "input": i, "k": k})
            for r in sheet.get("checks") or []:
                row = checks.setdefault(str(r.get("check")), {**r, "values": {}})
                for k, val in (r.get("values") or {}).items():
                    if str(k).isdigit() and int(k) in kmap:
                        row["values"][str(kmap[int(k)])] = val
            for a in sheet.get("auto") or []:
                auto[str(a.get("name"))] = auto.get(str(a.get("name")), 0) + int(a.get("failed") or 0)
            images += [{**img, "caption": f"{label}: {img.get('caption') or ''}"}
                       for img in sheet.get("images") or []]
            rec = sheet.get("recommendation") or {}
            head = str(rec.get("headline") or headline(rec) if rec else "")
            if rec.get("action") == "keep" and rec.get("variant") in kmap:
                head += f" (V{kmap[int(rec['variant'])]} here)"
            if head:
                reasons.append(f"{label} sheet: {head}.")
            qualities.append({"quality": q, "label": label, "part_id": e.get("part_id") or "",
                              "variants": list(kmap.values())})
    words = " and ".join(q["label"] for q in qualities)
    return {
        "aid_version": AID_VERSION, "kind": first.get("kind", ""),
        "kind_words": first.get("kind_words", ""), "quality": "",
        "recommendation": {"action": "none", "variant": None, "problem": "qualities",
                           "reasons": reasons[:6],
                           "headline": f"{words} side by side — nothing is ranked across "
                                       "them; judge them together"},
        "images": images, "variants": variants, "checks": list(checks.values()),
        "auto": [{"name": n, "failed": f} for n, f in auto.items()],
        "inputs": inputs, "cells": cells, "qualities": qualities,
    }


def without_sheets(doc: dict) -> dict:
    """The aid with no contact sheet — for a run whose results live in an
    isolation's store (isolated-try-deck): its pictures are never copied out of it,
    the aid is text only (measurements, checks, recommendation)."""
    doc = dict(doc)
    doc["sheets"] = []
    if isinstance(doc.get("groups"), list):
        doc["groups"] = [{**g, "sheets": []} if isinstance(g, dict) else g
                         for g in doc["groups"]]
    return doc


def write_artifact(doc: dict, *, task_id: Optional[str] = None,
                   subtask_id: Optional[str] = None, project: Optional[str] = None,
                   done_line: str = "", source: str = "",
                   created_by: str = "okuro-review-aid",
                   images: bool = True) -> tuple[str, dict]:
    """Store the sheets in okuro's image store, write the Stream-B report
    (audience user) and return ``(artifact id or 'REJECTED: …', view)``.
    ``images=False`` (results inside an isolation): no sheet is stored — the
    report is text only."""
    import uuid

    from okuro.sense.artifact_images import store_image
    from okuro.sense.artifacts import artifact_write

    if not images:
        doc = without_sheets(doc)
    art_id = str(uuid.uuid4())
    urls = []
    for n, p in enumerate(doc.get("sheets") or [], 1):
        try:
            row = store_image(Path(p).read_bytes(),
                              source=source or f"okuro review aid, batch {doc.get('batch')}",
                              caption=f"{doc['kind_words']}: inputs × variants ({n})",
                              artifact_id=art_id)
            urls.append(row["url"])
        except Exception as exc:  # noqa: BLE001 — the report still carries the tables
            log.warning("review aid: sheet %s not stored: %s", p, exc)
    rec = doc["recommendation"]
    if doc.get("mode") == "sweep":
        title = (f"Lever sweep — {doc['kind_words']}: {len(doc['levers'])} lever(s) × "
                 f"{len(doc['inputs'])} input(s)")
    elif doc.get("mode") == "per_recipe":
        title = (f"Test sheet — {doc['kind_words']}: {len(doc['groups'])} Recipes, "
                 "each judged on its own")
    else:
        title = (f"Review aid — {doc['kind_words']}: {len(doc['variants'])} variant(s) × "
                 f"{len(doc['inputs'])} input(s)")
    summary = ((f"Nothing to rank: {headline(rec)}. " if rec.get("action") == "none"
                else f"Recommended (not applied): {headline(rec)}. ")
               + " ".join((rec.get("reasons") or [])[:2]))
    body = render_markdown(doc, image_refs=urls, done_line=done_line)
    aid = artifact_write(kind="report", title=title, summary=summary, body=body,
                         media_type="text/markdown", task_id=task_id, subtask_id=subtask_id,
                         project=project, created_by=created_by, audience="user",
                         artifact_id=art_id)
    return str(aid), view(doc, urls)


def prepare(result: dict, *, work_dir: Path, port=None) -> Optional[str]:
    """Inside the test_batch unit: build the aid next to the result and
    return the aid.json path, or None. Never raises — a batch never fails
    because its review aid could not be built."""
    try:
        from okuro.media.review_aid.ports import LocalPort

        doc = build(result, port=port or LocalPort(), work_dir=Path(work_dir))
        from okuro.extensions.isolation import outputs_elsewhere

        if doc and outputs_elsewhere():
            # the results live in an isolation's store: no contact sheet of
            # them stays in okuro's folders — the aid is text only
            for p in doc.get("sheets") or []:
                Path(p).unlink(missing_ok=True)
            doc = without_sheets(doc)
            (Path(work_dir) / "aid.json").write_text(json.dumps(doc, indent=1, default=str))
        if doc and doc.get("mode") == "sweep" and port is None:
            # levers W2: proven / no_effect go back onto the version's levers
            from okuro.media.review_aid import effect as E

            try:
                doc["written_back"] = E.write_back(doc)
            except Exception as exc:  # noqa: BLE001 — the aid still shows
                doc["written_back"] = {"written": None, "error": str(exc)[:200]}
            (Path(work_dir) / "aid.json").write_text(json.dumps(doc, indent=1, default=str))
        return str(Path(work_dir) / "aid.json") if doc else None
    except Exception as exc:  # noqa: BLE001
        log.warning("review aid not built: %r", exc)
        return None


__all__ = ["AID_VERSION", "FLAGS", "PREFER", "QUALITY_ORDER", "auto_words", "build", "combine",
           "compare_sets", "headline", "prepare", "recommend",
           "render_markdown", "variants_of", "view", "without_sheets", "write_artifact"]
