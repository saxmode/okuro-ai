# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: THE EFFECT STRIP (Recipe levers W2 package 2.4, plan 74c10a6a §3
#          step 3): the review aid of a lever SWEEP batch. Per swept lever a
#          strip low · default · high per input, the per-kind measurements
#          (picture/depth: edge strength, sharpness, clipped; video: motion,
#          flicker; audio/speech: length, loudness, speech rate; text: words,
#          word diversity; transcript: word error vs a reference) and a
#          verdict "effect visible · direction matches the claim · cost +x s".
#          EVERY output a run made is compared (the primary result + its
#          extras, meta.extras: a MoGe run's normal map and mask), so a lever
#          is `no_effect` only when NO output changes, and the verdict names
#          the output that did. Cost = same-input pairs of warm runs only
#          (measure.warm_up_runs: model load, reload, first run per input);
#          no such pair -> "cost not measurable". When the measured effect
#          disagrees with the claimed term, the strip PROPOSES the vocabulary
#          term it acts like ("acts like: motion") — never remaps; the owner
#          renames at curation (`term: <lever> = <term>`). write_back stores
#          proven / no_effect in place on a DRAFT only; on a tested/live
#          version the statuses stay with this aid (job_run.review_aid) and
#          the owner's keep / make-live writes them INTO that version
#          (recipes.curate_levers) — no extra draft version.
#          Built from a STORED batch result alone (files through a port), so
#          it renders without GPU. as_sweep turns a version-comparison batch
#          whose versions differ in one setting into a sweep (the MoGe
#          refine_steps fixture).
# index: EFFECT_METRICS / TERM_CLAIMS / TEXT_SAME_PCT · is_sweep · as_sweep ·
#        split_positions · build (outputs, cost, acts_like) · verdict ·
#        render_markdown · view · write_back
# AGENT_HEADER_END -->
"""Effect strips — what a lever does, measured."""

from __future__ import annotations

import json
import statistics
from pathlib import Path
from typing import Any, Callable, Optional

from okuro.media.review_aid import kinds as K
from okuro.media.review_aid import measure as M

#: the measurements an effect strip shows per review kind (family fallback)
EFFECT_METRICS: dict[str, tuple[str, ...]] = {
    "picture": ("edge_strength", "sharpness", "clipped_pct"),
    "depth": ("edge_strength", "sharpness", "clipped_pct", "edge_agree"),
    "video": ("motion", "flicker"),
    "speech": ("duration_s", "rms_db", "speech_rate"),
    "audio": ("duration_s", "rms_db"),
    "music": ("duration_s", "rms_db"),
    "text": ("words", "word_diversity"),
    "3d": ("faces",),
}
#: the claim a vocabulary term makes when the lever names none itself:
#: (family, term) -> (metric, +1 = "more" raises it / -1 lowers it).
#: A lever's own effect.metric + effect.expect ("up"/"down") wins.
TERM_CLAIMS: dict[tuple[str, str], tuple[str, int]] = {
    ("picture", "sharpness"): ("sharpness", 1), ("picture", "detail"): ("sharpness", 1),
    ("picture", "resolution"): ("sharpness", 1),
    ("video", "motion"): ("motion", 1), ("video", "smoothness"): ("flicker", -1),
    ("video", "length"): ("duration_s", 1),
    ("audio", "pace"): ("speech_rate", 1), ("audio", "length"): ("duration_s", 1),
    ("audio", "energy"): ("rms_db", 1),
    ("text", "creativity"): ("word_diversity", 1), ("text", "length"): ("words", 1),
    ("text", "answer_detail"): ("words", 1), ("text", "accuracy"): ("word_error_pct", -1),
    ("3d", "detail"): ("faces", 1),
}
#: below this mean pixel difference (0..255) two results look the same —
#: the review aid's own threshold, one definition
def _same_diff() -> dict:
    from okuro.media.review_aid.aid import SAME_DIFF

    return SAME_DIFF


#: two texts at or above this similarity % read as the same answer
TEXT_SAME_PCT = 97.0
METRIC_WORDS = {"speech_rate": "words per minute", "word_diversity": "word diversity %",
                "word_error_pct": "word error %", "mean_diff": "pixel diff vs default"}
POS_ORDER = {"low": 0, "mid": 1, "default": 2, "high": 3}
#: what write_back answers for a tested / live version: nothing is written
#: now — the owner's keep / make-live writes the statuses into it
DEFERRED = "applied at curation"


def is_sweep(result: Optional[dict]) -> bool:
    rows = list((result or {}).get("results") or []) + list((result or {}).get("failed") or [])
    return any(isinstance(r.get("sweep"), dict) for r in rows)


def _input_key(row: dict) -> tuple:
    return (str(row.get("image") or ""), str(row.get("words") or ""), row.get("seed"))


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _mean(vals) -> Optional[float]:
    nums = [float(v) for v in vals if _num(v)]
    return round(statistics.fmean(nums), 2) if nums else None


def _separates(vals: list[float]) -> bool:
    from okuro.media.review_aid.aid import _separates as sep

    return len(vals) >= 2 and sep(vals)


# ---- a version batch as a sweep (fixture / backfill) ---------------------------

def as_sweep(result: dict, *, lever: dict, values_by_version: dict, default_version: int,
             max_inputs: int = 2) -> dict:
    """A test_batch result whose versions differ ONLY in one setting, read as
    a sweep of that setting: each row gets ``sweep`` {lever, term, position,
    value, default} and (off-default) ``lever_values``; the default
    version's rows are the default runs. ``lever`` = the lever definition
    (carried as ``sweep_levers`` because those versions declare none). The
    first ``max_inputs`` inputs are kept (decision D4: 2 inputs)."""
    default = values_by_version[default_version]
    keep: list[tuple] = []
    out_rows = {"results": [], "failed": []}
    for part in ("results", "failed"):
        for r in result.get(part) or []:
            v = r.get("version")
            if v not in values_by_version:
                continue
            key = _input_key(r)
            if key not in keep:
                if len(keep) >= max_inputs:
                    continue
                keep.append(key)
            value = values_by_version[v]
            row = {**r, "version_run": v, "version": int(default_version)}
            if v == default_version:
                row["sweep"] = {"lever": None, "term": "", "position": "default", "value": None}
            else:
                row["sweep"] = {"lever": lever["id"], "term": lever.get("term") or "",
                                "position": "low" if value < default else "high",
                                "value": value, "default": default}
                row["lever_values"] = {lever["id"]: value}
            out_rows[part].append(row)
    return {**{k: v for k, v in result.items() if k not in ("results", "failed")},
            **out_rows, "sweep_levers": [lever],
            "sweep_from": {"versions": {str(k): v for k, v in values_by_version.items()},
                           "default_version": default_version}}


def split_positions(rows: list[dict]) -> list[dict]:
    """Sweep rows with ONE value per (lever, position). A sweep whose default
    sits on a range end tries the other end AND the middle — both on the same
    side, so both were labelled ``low`` (or ``high``) and the strip averaged
    two values under one column (MEASURED: MoGe detail_level 0 and 4 shown
    as "low 4"). The value nearer the default becomes ``mid``."""
    vals: dict[tuple, set] = {}
    defaults: dict[str, Any] = {}
    for r in rows:
        sw = r.get("sweep") or {}
        if sw.get("lever") and sw.get("position") in ("low", "high") and _num(sw.get("value")):
            vals.setdefault((sw["lever"], sw["position"]), set()).add(sw["value"])
            if "default" in sw:
                defaults[sw["lever"]] = sw["default"]
    inner: dict[tuple, Any] = {}
    for (lid, pos), vs in vals.items():
        d = defaults.get(lid)
        if len(vs) == 2 and _num(d):
            inner[(lid, pos)] = min(vs, key=lambda v: abs(v - d))
    if not inner:
        return rows
    out = []
    for r in rows:
        sw = r.get("sweep") or {}
        key = (sw.get("lever"), sw.get("position"))
        if key in inner and sw.get("value") == inner[key]:
            r = {**r, "sweep": {**sw, "position": "mid"}}
        out.append(r)
    return out


# ---- build -------------------------------------------------------------------

def _claim(lever: dict, fam: str, kind: str) -> Optional[dict]:
    eff = lever.get("effect") or {}
    if eff.get("metric") and eff.get("expect") in ("up", "down", 1, -1):
        sign = 1 if eff["expect"] in ("up", 1) else -1
        return {"metric": str(eff["metric"]), "sign": sign, "source": "lever"}
    term = str(lever.get("term") or "")
    for key in ((kind, term), (fam, term)):
        if key in TERM_CLAIMS:
            m, s = TERM_CLAIMS[key]
            return {"metric": m, "sign": s, "source": f"term {term}"}
    return None


def _claim_words(c: Optional[dict]) -> str:
    if not c:
        return ""
    return f"{METRIC_WORDS.get(c['metric'], c['metric'].replace('_', ' '))} " \
           f"{'up' if c['sign'] > 0 else 'down'}"


def _median(vals) -> Optional[float]:
    nums = [float(v) for v in vals if _num(v)]
    return round(statistics.median(nums), 2) if nums else None


def _monotonic(series: list[float]) -> bool:
    steps = [b - a for a, b in zip(series, series[1:])]
    return all(x >= 0 for x in steps) or all(x <= 0 for x in steps)


def acts_like(*, kind: str, fam: str, order: list[str], positions: dict, by_pos: dict,
              claim: Optional[dict], direction: str, own_term: str,
              vocab: Optional[list[str]] = None) -> Optional[dict]:
    """The vocabulary term a lever's MEASURED effect matches when it does not
    match its claimed term — a proposal for the owner, never a remap. Only
    for ordered (numeric) values over >= 3 positions: a TERM_CLAIMS metric
    of this kind that moves beyond noise, monotonically and the term's way
    (a higher value gives MORE of the term — an inverted match is no clean
    rename). None when the claim is shown (direction ``matches``) or nothing
    else moves. ``vocab`` = the Module's terms (a proposal must be one of them
    when the Module has a vocabulary)."""
    if direction == "matches" or len(order) < 3 or not all(_num(positions[p]) for p in order):
        return None
    best = None
    seen_metrics = {(claim or {}).get("metric")}
    for (k, term), (metric, sign) in TERM_CLAIMS.items():
        if k not in (kind, fam) or term == own_term or metric in seen_metrics:
            continue
        if vocab and term not in vocab:
            continue
        series = [by_pos[p].get(metric) for p in order]
        if not all(_num(v) for v in series) or not _separates(series) \
                or not _monotonic(series):
            continue
        more = (series[-1] - series[0] > 0) == (sign > 0)
        if not more:
            continue
        seen_metrics.add(metric)
        spread = abs(series[-1] - series[0]) / max(1e-9, statistics.fmean(abs(v) for v in series))
        cand = {"term": term, "metric": metric, "series": series, "spread": round(spread, 3)}
        if best is None or cand["spread"] > best["spread"]:
            best = cand
    return best


def _acts_words(a: Optional[dict]) -> str:
    if not a:
        return ""
    m = METRIC_WORDS.get(a["metric"]) or _aid_words(a["metric"])
    return (f"acts like: {a['term']} ({m} {' → '.join(f'{v:g}' for v in a['series'])}) — "
            f"rename the term at curation if it fits")


def build(result: dict, *, port, work_dir: Path, title: str = "") -> dict:
    """The effect-strip aid of one sweep batch result (JSON-safe; sheets in
    ``work_dir``, one per lever)."""
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    results = split_positions(list(result.get("results") or []))
    failed = split_positions(list(result.get("failed") or []))
    rows = results + failed
    first = rows[0] if rows else {}
    rid, version = str(first.get("recipe_id") or ""), first.get("version")
    recipe = (port.recipe(rid, version) if rid and isinstance(version, int) else None) or {}
    module_id = str(recipe.get("module") or rid.split("/", 1)[0])
    module = (port.module(module_id) if module_id else None) or {}
    out_type = str((module.get("output") or {}).get("type") or "")
    vocab = [str(t.get("term")) for t in (module.get("lever_vocab") or [])
             if isinstance(t, dict) and t.get("term")]
    declared = {lv.get("id"): lv for lv in (recipe.get("levers") or []) if isinstance(lv, dict)}
    for lv in result.get("sweep_levers") or []:
        declared.setdefault(lv.get("id"), lv)

    inputs: list[dict] = []
    ikey: dict[tuple, int] = {}
    for r in rows:
        key = _input_key(r)
        if key not in ikey:
            ikey[key] = len(inputs)
            inputs.append({"image": r.get("image") or None, "words": r.get("words") or "",
                           "seed": r.get("seed"), "reference": r.get("reference") or None})

    # every run once: its cell (asset, extras, metrics, time) keyed (input, lever, position)
    first_item = None
    cells: list[dict] = []
    for r in results:
        aid = (r.get("asset_ids") or [None])[0]
        item = port.item(aid) if aid else None
        first_item = first_item or item
        sw = r.get("sweep") or {}
        extras = {str(e.get("kind")): e.get("id") for e in (item or {}).get("extras") or []
                  if isinstance(e, dict) and e.get("id") and e.get("kind")}
        cells.append({"input": ikey[_input_key(r)], "lever": sw.get("lever"),
                      "position": sw.get("position") or "default", "value": sw.get("value"),
                      "asset_id": aid, "item": item or {}, "wall_s": (item or {}).get("wall_s"),
                      "at": (item or {}).get("made_at"), "extras": extras,
                      "version_run": r.get("version_run")})
    for r in failed:
        sw = r.get("sweep") or {}
        cells.append({"input": ikey[_input_key(r)], "lever": sw.get("lever"),
                      "position": sw.get("position") or "default", "value": sw.get("value"),
                      "failed": str(r.get("error") or "failed")[:200], "extras": {}})
    kind = K.kind_of(first_item, out_type)
    fam = K.FAMILY.get(kind, "picture")
    metric_keys = EFFECT_METRICS.get(kind) or EFFECT_METRICS.get(fam) or ()
    input_files = {i: (port.file(inp["image"]) if inp["image"] else None)
                   for i, inp in enumerate(inputs)}
    files: dict[int, Optional[Path]] = {}
    extra_files: dict[tuple[int, str], Optional[Path]] = {}
    for n, c in enumerate(cells):
        if c.get("failed"):
            continue
        f = port.file(c["asset_id"]) if c.get("asset_id") else None
        files[n] = f
        for ek, eid in c["extras"].items():
            extra_files[(n, ek)] = port.file(eid)
        m = M.measure(fam, f, input_files.get(c["input"]) if fam == "picture" else None)
        inp = inputs[c["input"]]
        if fam == "audio" and kind == "speech" and _num(m.get("duration_s")) \
                and m["duration_s"] > 0 and inp["words"]:
            m["speech_rate"] = round(len(inp["words"].split()) / m["duration_s"] * 60, 1)
        if fam == "text" and inp.get("reference") and f is not None:
            try:
                we = M.word_error(Path(f).read_text(encoding="utf-8", errors="replace"),
                                  str(inp["reference"]))
                if we is not None:
                    m["word_error_pct"] = we
            except OSError:
                pass
        c["metrics"] = m
    if any(_num((c.get("metrics") or {}).get("word_error_pct")) for c in cells):
        metric_keys = tuple(metric_keys) + ("word_error_pct",)
    # timing: one rule (measure.warm_up_runs) — the model load, a reload and
    # the first run on each input are not a setting's cost
    ok_n = [n for n, c in enumerate(cells) if not c.get("failed")]
    warm = {ok_n[x] for x in M.warm_up_runs(
        [{"wall_s": cells[n].get("wall_s"), "at": cells[n].get("at"),
          "input": cells[n]["input"]} for n in ok_n], per_input=True)}
    for n in warm:
        cells[n]["warm_up"] = True
    defaults = {c["input"]: n for n, c in enumerate(cells) if c["position"] == "default"
                and c.get("lever") is None}
    same_thr = _same_diff().get(fam)

    levers_out: list[dict] = []
    for lid in [x for x in dict.fromkeys(c["lever"] for c in cells) if x]:
        lv = declared.get(lid) or {"id": lid}
        mine = [n for n, c in enumerate(cells) if c["lever"] == lid]
        positions: dict[str, Any] = {"default": None}
        for n in mine:
            positions[cells[n]["position"]] = cells[n]["value"]
        positions["default"] = next((r["sweep"]["default"] for r in rows
                                     if (r.get("sweep") or {}).get("lever") == lid
                                     and "default" in r["sweep"]), None)
        order = sorted(positions, key=lambda p: POS_ORDER.get(p, 9))
        if all(_num(positions[p]) for p in order):
            order = sorted(order, key=lambda p: (positions[p], POS_ORDER.get(p, 9)))
        strip: list[dict] = []
        deltas: list[dict] = []
        cost_pairs: dict[str, list[float]] = {}
        for i in range(len(inputs)):
            dn = defaults.get(i)
            for p in order:
                n = dn if p == "default" else next(
                    (x for x in mine if cells[x]["input"] == i and cells[x]["position"] == p), None)
                c = cells[n] if n is not None else {}
                strip.append({"input": i, "position": p, "value": positions[p],
                              "asset_id": c.get("asset_id"), "failed": c.get("failed")
                              or (None if c else "no run"),
                              "outputs": dict(c.get("extras") or {}),
                              "metrics": {k: (c.get("metrics") or {}).get(k) for k in metric_keys},
                              "wall_s": c.get("wall_s"), "warm_up": bool(c.get("warm_up")),
                              "_n": n})
                if p != "default" and n is not None and dn is not None \
                        and not c.get("failed") and not cells[dn].get("failed"):
                    d = M.pair(fam, files.get(n), files.get(dn), cells[dn].get("metrics") or {},
                               c.get("metrics") or {})
                    deltas.append({"input": i, "position": p, "output": kind, **d})
                    # every side output both runs made (meta.extras), per kind
                    for ek in sorted(set(c.get("extras") or {}) & set(cells[dn]["extras"])):
                        de = M.pair(K.FAMILY.get(ek, "picture"), extra_files.get((n, ek)),
                                    extra_files.get((dn, ek)), {}, {})
                        deltas.append({"input": i, "position": p, "output": ek, **de})
                    if not c.get("warm_up") and not cells[dn].get("warm_up") \
                            and _num(c.get("wall_s")) and _num(cells[dn].get("wall_s")):
                        cost_pairs.setdefault(p, []).append(c["wall_s"] - cells[dn]["wall_s"])
        by_pos = {p: {k: _mean([s["metrics"].get(k) for s in strip if s["position"] == p])
                      for k in metric_keys} for p in order}

        # visible? — per output: the primary result, then every side output
        why_visible: list[str] = []
        prim = [d for d in deltas if d["output"] == kind]
        diffs = [d["mean_diff"] for d in prim if _num(d.get("mean_diff"))]
        if same_thr is not None and diffs:
            top = max(diffs)
            if top >= same_thr:
                why_visible.append(f"pixel difference vs default up to {top:g} of 255")
        for k in metric_keys:
            vals = [by_pos[p][k] for p in order if _num(by_pos[p].get(k))]
            if len(vals) == len(order) and _separates(vals):
                why_visible.append(f"{METRIC_WORDS.get(k, k.replace('_', ' '))} "
                                   f"{' → '.join(f'{v:g}' for v in vals)}")
        sims = [d["same_pct"] for d in prim if _num(d.get("same_pct"))]
        if sims and min(sims) < TEXT_SAME_PCT:
            why_visible.append(f"text changes (as low as {min(sims):g} % the same)")
        if same_thr is not None and diffs and max(diffs) < same_thr:
            # pictures / clips: below the same-look threshold nobody can SEE a
            # change, whatever a measure says — that is no visible effect
            why_visible = []
        changed = [kind] if why_visible else []
        side_diffs: dict[str, float] = {}
        for ek in dict.fromkeys(d["output"] for d in deltas if d["output"] != kind):
            ed = [d["mean_diff"] for d in deltas if d["output"] == ek and _num(d.get("mean_diff"))]
            thr = _same_diff().get(K.FAMILY.get(ek, "picture"))
            if ed:
                side_diffs[ek] = max(ed)
            if ed and thr is not None and max(ed) >= thr:
                changed.append(ek)
                why_visible.append(f"{_kind_words(ek)}: pixel difference vs default up to "
                                   f"{max(ed):g} of 255")
        visible = bool(changed)

        claim = _claim(lv, fam, kind)
        direction = "unchecked"
        if claim and all(_num(positions[p]) for p in order):
            series = [by_pos[p].get(claim["metric"]) for p in order]
            if all(_num(v) for v in series):
                if not _separates(series):
                    direction = "flat"
                else:
                    trend = series[-1] - series[0]
                    direction = "matches" if (trend > 0) == (claim["sign"] > 0) else "opposite"
            else:
                direction = "unmeasured"
        alike = acts_like(kind=kind, fam=fam, order=order, positions=positions, by_pos=by_pos,
                          claim=claim, direction=direction, own_term=str(lv.get("term") or ""),
                          vocab=vocab) if visible else None
        time_s = {p: _median([s["wall_s"] for s in strip if s["position"] == p
                              and s.get("asset_id") and not s["warm_up"]]) for p in order}
        costs = {p: _median(v) for p, v in cost_pairs.items()}
        cost = max((c for c in costs.values() if _num(c)), default=None)
        timed = any(_num(s.get("wall_s")) for s in strip)
        status = "proven" if visible else "no_effect"
        levers_out.append({
            "id": lid, "term": lv.get("term") or "", "label": lv.get("label") or lid,
            "says": lv.get("says") or "", "target": (lv.get("targets") or [None])[0],
            "positions": [{"position": p, "value": positions[p]} for p in order],
            "strip": [{k: v for k, v in s.items() if k != "_n"} for s in strip],
            "deltas": deltas, "metrics": by_pos, "metric_keys": list(metric_keys),
            "visible": visible, "why": why_visible[:4], "claim": claim,
            "outputs_changed": changed, "output": kind,
            "shown_output": kind if (kind in changed or not changed) else changed[0],
            "side_diffs": side_diffs,
            "direction": direction, "acts_like": alike, "time_s": time_s,
            "cost_s": cost, "cost_by_position": costs, "status": status,
            "verdict": verdict(visible, direction, claim, cost, diffs, same_thr,
                               changed=changed, primary=kind, acts=alike,
                               cost_unmeasurable=timed and cost is None,
                               compared=list(side_diffs), term=str(lv.get("term") or "")),
        })

    proven = [x["id"] for x in levers_out if x["status"] == "proven"]
    dead = [x["id"] for x in levers_out if x["status"] == "no_effect"]
    doc: dict[str, Any] = {
        "aid_version": 1, "mode": "sweep", "batch": result.get("batch"), "kind": kind,
        "family": fam, "kind_words": _kind_words(kind), "module": module_id,
        "recipe_id": rid, "version": version, "quality": first.get("quality") or "quick",
        "inputs": [{"n": i + 1, **inp} for i, inp in enumerate(inputs)],
        "levers": levers_out, "not_swept": list(result.get("not_swept") or []),
        "sweep_from": result.get("sweep_from"),
    }
    doc["recommendation"] = {
        "action": "sweep", "variant": None, "problem": "",
        "headline": (f"{len(proven)} of {len(levers_out)} lever(s) show an effect"
                     + (f" · no effect: {', '.join(dead)}" if dead else "")),
        "reasons": [f"{x['label']}: {x['verdict']}" for x in levers_out][:6],
    }
    doc["sheets"] = _sheets(doc, cells, files, input_files, work_dir, title=title,
                            extra_files=extra_files)
    (work_dir / "aid.json").write_text(json.dumps(doc, indent=1, default=str))
    return doc


def verdict(visible: bool, direction: str, claim: Optional[dict], cost: Optional[float],
            diffs: list, same_thr: Optional[float], *, changed: Optional[list] = None,
            primary: str = "", acts: Optional[dict] = None,
            cost_unmeasurable: bool = False, compared: Optional[list] = None,
            term: str = "") -> str:
    """``effect visible · direction matches the claim (sharpness up) · cost +0.9 s``
    — plus, when they apply: which output changed (a side output such as the
    normal map), the vocabulary term the measured effect acts like, and
    "cost not measurable" when no same-input pair of warm runs exists."""
    parts = []
    side = [o for o in (changed or []) if o != primary]
    if visible:
        if side and primary in (changed or []):
            parts.append("effect visible in the " + " and the ".join(
                _kind_words(o) for o in [primary] + side))
        elif side:
            parts.append(f"effect visible in the {' and the '.join(_kind_words(o) for o in side)}"
                         f" — the {_kind_words(primary)} itself stays the same")
        else:
            parts.append("effect visible")
    elif diffs and same_thr is not None:
        parts.append(f"no visible effect (largest pixel difference {max(diffs):g} of 255, "
                     f"below {same_thr:g})")
    else:
        parts.append("no visible effect")
    if not visible and compared:
        parts.append("no change in the " + " or the ".join(_kind_words(o) for o in compared)
                     + " either")
    cw = _claim_words(claim)
    if not visible and direction == "matches":
        parts.append(f"the measure moves as claimed ({cw}) but too little to see")
        direction = "shown"     # already said
    parts.append({
        "matches": f"direction matches the claim ({cw})",
        "opposite": f"direction OPPOSITE to the claim ({cw})",
        "flat": f"claim not shown — {cw.rsplit(' ', 1)[0] if cw else 'the measure'} stays flat",
        "unmeasured": f"claim not measurable here ({cw})",
        "shown": "",
    }.get(direction, f"the claimed term {term} has no measure for a {_kind_words(primary)}"
          if term and primary else "no direction claim to check"))
    if acts:
        parts.append(_acts_words(acts))
    parts = [p for p in parts if p]
    if _num(cost):
        parts.append(f"cost {'+' if cost >= 0 else '−'}{abs(cost):g} s")
    elif cost_unmeasurable:
        parts.append("cost not measurable (no same-input pair of warm runs)")
    return " · ".join(parts)


def _kind_words(kind: str) -> str:
    from okuro.media.review_aid.aid import KIND_WORDS

    return KIND_WORDS.get(kind, kind)


# ---- sheets: one strip per lever ------------------------------------------------

def _sheets(doc: dict, cells: list[dict], files: dict, input_files: dict, work_dir: Path,
            *, title: str = "", extra_files: Optional[dict] = None) -> list[str]:
    from okuro.media.review_aid import aid as A
    from okuro.media.review_aid import sheets as S

    fam = doc["family"]
    out: list[str] = []
    try:
        for lv in doc["levers"]:
            # the strip shows the output that changed: a lever that moves only
            # a side output (the normal map) is shown on that output
            shown = lv.get("shown_output") or doc["kind"]
            side = shown != doc["kind"]
            sfam = K.FAMILY.get(shown, "picture") if side else fam
            heads = [f"{p['position']} · {p['value'] if p['value'] is not None else '?'}"
                     for p in lv["positions"]]
            rows = []
            for i, inp in enumerate(doc["inputs"]):
                row: dict = {"label": f"input {i + 1}: " + (inp.get("words") or "")[:90],
                             "cells": [], "captions": []}
                if input_files.get(i) is not None:
                    try:
                        row["input"] = S.picture_cell(input_files[i])
                    except Exception:  # noqa: BLE001
                        row["input"] = S.label_cell("input unreadable")
                for s in [s for s in lv["strip"] if s["input"] == i]:
                    n = next((x for x, c in enumerate(cells) if c.get("asset_id")
                              and c.get("asset_id") == s.get("asset_id")), None)
                    c = {"failed": s.get("failed"), "metrics": {} if side or n is None
                         else cells[n].get("metrics"), "wall_s": s.get("wall_s")}
                    row["captions"].append(_caption(s, [] if side else lv["metric_keys"]))
                    f = None if n is None else ((extra_files or {}).get((n, shown)) if side
                                                else files.get(n))
                    row["cells"].append(A._cell(sfam, c, f, work_dir, i, n or 0, S))
                rows.append(row)
            wide = fam == "video"
            paths = S.grid(rows, heads, work_dir / f"effect-{lv['id']}.png",
                           title=title or (f"{lv['label']} ({lv['id']}) — "
                                           f"{'effect visible' if lv['visible'] else 'no effect'}"
                                           + (f" in the {_kind_words(shown)}" if side else "")
                                           + (f" · cost {lv['cost_s']:+g} s"
                                              if _num(lv['cost_s']) else "")),
                           cell_w=S.VIDEO_W if wide else S.CELL,
                           cell_h=S.VIDEO_H if wide else S.CELL)
            lv["sheet"] = str(paths[0]) if paths else None
            out += [str(p) for p in paths[:1]]
    except ImportError:                                     # Pillow / numpy missing
        return []
    return out


_SHORT = {"edge_strength": "edges {}", "sharpness": "sharp {}", "clipped_pct": "clip {}%",
          "edge_agree": "agree {}%", "motion": "motion {}", "flicker": "flicker {}",
          "duration_s": "{} s", "rms_db": "{} dB", "speech_rate": "{} wpm", "words": "{} words",
          "word_diversity": "div {}%", "word_error_pct": "WER {}%", "faces": "{} faces"}


def _caption(s: dict, keys: list[str]) -> str:
    if s.get("failed"):
        return "FAILED"
    parts = [f"{s['wall_s']:.1f} s"] if _num(s.get("wall_s")) else []
    for k in keys:
        v = (s.get("metrics") or {}).get(k)
        if _num(v):
            parts.append(_SHORT.get(k, k + " {}").format(f"{v:g}"))
    return " · ".join(parts[:4])


# ---- the owner's document + the gate view ------------------------------------------

def _fmt(v) -> str:
    return "—" if v is None else (f"{v:g}" if isinstance(v, float) else str(v))


def render_markdown(doc: dict, *, image_refs: Optional[list[str]] = None,
                    done_line: str = "") -> str:
    rec = doc["recommendation"]
    out = [f"**Lever sweep (automatic measurement — you decide): {rec['headline']}**", ""]
    out += [f"- {r}" for r in rec.get("reasons") or []]
    if done_line:
        out += ["", done_line]
    out += ["", f"`{doc['recipe_id']}` v{doc['version']} · {doc['quality']} · "
                f"{len(doc['inputs'])} input(s) · {doc['kind_words']}"]
    refs = list(image_refs or [])
    for n, lv in enumerate(doc["levers"]):
        out += ["", f"## {lv['label']} (`{lv['id']}` → {lv['term'] or 'no term'}) — "
                    f"**{lv['status']}**", "", lv["verdict"]]
        if lv.get("says"):
            out += ["", f"_Claim: {lv['says']}_"]
        if n < len(refs):
            out += ["", f"![{lv['label']}: low · default · high per input]({refs[n]})"]
        heads = [f"{p['position']} {_fmt(p['value'])}" for p in lv["positions"]]
        out += ["", "| measured | " + " | ".join(heads) + " |",
                "|---|" + "|".join("---" for _ in heads) + "|"]
        for k in lv["metric_keys"]:
            from okuro.media.review_aid.aid import METRIC_WORDS as AW

            out.append(f"| {METRIC_WORDS.get(k) or AW.get(k, k)} | "
                       + " | ".join(_fmt(lv["metrics"][p["position"]].get(k))
                                    for p in lv["positions"]) + " |")
        out.append("| time per run s | " + " | ".join(_fmt(lv["time_s"].get(p["position"]))
                                                    for p in lv["positions"]) + " |")
        if lv["deltas"]:
            out += ["", "| input | vs default | output | pixel diff | text same % |",
                    "|---|---|---|---|---|"]
            for d in lv["deltas"]:
                out.append(f"| {d['input'] + 1} | {d['position']} | "
                           f"{_kind_words(d.get('output') or doc['kind'])} | "
                           f"{_fmt(d.get('mean_diff'))} | {_fmt(d.get('same_pct'))} |")
    if doc.get("not_swept"):
        out += ["", "## Not swept", ""]
        out += [f"- `{s['id']}` — {s['reason']}" for s in doc["not_swept"]]
    if doc.get("sweep_from"):
        out += ["", f"_Read as a sweep from a version batch: {doc['sweep_from']}_"]
    wb = doc.get("written_back") or {}
    if wb.get("deferred"):
        out += ["", f"_Lever statuses not written yet: they stay with this sweep and your keep / "
                    f"make-live answer writes them into v{doc['version']} — no new version. "
                    f"Measured: {wb.get('levers')}_"]
    elif wb:
        out += ["", f"_Lever statuses written: {wb}_"]
    out += ["", "_Measured from the files — every output a run made (the result and its side "
                "outputs); \"visible\" = a pixel difference vs the default above the review "
                "aid's same-look threshold, or a measure that moves beyond noise (3 % / 0.5). "
                "Cost = same-input pairs of warm runs: the model load, a reload and the first "
                "run on each input are left out._"]
    return "\n".join(out)


def view(doc: dict, image_urls: list[str]) -> dict:
    """The compact form a review gate carries — the shape the web UI's
    EffectStrips reads (and the onboarding curation step consumes)."""
    urls = list(image_urls)
    return {
        "aid_version": 1, "mode": "sweep", "kind": doc["kind"], "kind_words": doc["kind_words"],
        "recipe_id": doc["recipe_id"], "version": doc["version"],
        "recommendation": doc["recommendation"],
        "images": [{"url": u, "caption": f"{lv['label']}: low · default · high"}
                   for u, lv in zip(urls, doc["levers"])],
        "variants": [], "checks": [], "auto": [], "cells": [],
        "inputs": [{"n": i["n"], "image": i.get("image"), "words": str(i.get("words") or "")[:200]}
                   for i in doc["inputs"]],
        "effects": [{
            "id": lv["id"], "term": lv["term"], "label": lv["label"], "says": lv["says"],
            "status": lv["status"], "visible": lv["visible"], "direction": lv["direction"],
            "claim": lv["claim"], "cost_s": lv["cost_s"], "verdict": lv["verdict"],
            "outputs_changed": lv.get("outputs_changed") or [],
            "acts_like": lv.get("acts_like"),
            "why": lv["why"], "image": urls[n] if n < len(urls) else None,
            "positions": lv["positions"], "metric_keys": lv["metric_keys"],
            "metric_words": {k: METRIC_WORDS.get(k) or _aid_words(k) for k in lv["metric_keys"]},
            "metrics": lv["metrics"], "time_s": lv["time_s"],
            "cells": [{"input": s["input"], "position": s["position"], "value": s["value"],
                       "asset_id": s.get("asset_id"), "failed": s.get("failed")}
                      for s in lv["strip"]],
        } for n, lv in enumerate(doc["levers"])],
        "not_swept": doc.get("not_swept") or [],
        "written_back": doc.get("written_back"),
    }


def _aid_words(k: str) -> str:
    from okuro.media.review_aid.aid import METRIC_WORDS as AW

    return AW.get(k, k.replace("_", " "))


# ---- write the statuses back ------------------------------------------------------

def measured_effect(lv: dict, batch: Optional[str]) -> dict:
    """What a swept lever's ``effect`` carries from this sweep (the same
    fields on a draft written now and on a version curated later)."""
    return {"status": lv["status"], "batch": batch,
            "metric": (lv.get("claim") or {}).get("metric") or (lv.get("metric_keys") or [""])[0],
            "result": lv["verdict"], "direction": lv["direction"], "cost_s": lv["cost_s"],
            **({"outputs_changed": lv["outputs_changed"]} if lv.get("outputs_changed") else {}),
            **({"acts_like": lv["acts_like"]["term"]} if lv.get("acts_like") else {})}


def write_back(doc: dict, *, get: Optional[Callable] = None, write: Optional[Callable] = None,
               created_by: str = "okuro-review-aid-sweep") -> dict:
    """Store each swept lever's ``effect`` (status proven / no_effect, batch,
    metric, result) on a DRAFT version, in place, through ``recipes.write``.

    A tested / live version is NOT written: a new draft per sweep made a
    second version (MoGe v5, Film v5) while the owner was deciding on the
    tested one. Its statuses stay with this aid (aid.json + the gate's
    job_run.review_aid, keyed recipe_id + version) and the owner's keep /
    make-live writes them INTO the version he keeps
    (gate_effects.measured_effects -> recipes.curate_levers) — one version.
    Levers the version does not declare (a fixture read through
    :func:`as_sweep`) are not written."""
    if get is None or write is None:
        from okuro.ai_models import recipes as R

        get, write = get or R.get, write or R.write
    rec = get(doc["recipe_id"], doc["version"])
    if not rec:
        return {"written": None, "skipped": f"no {doc['recipe_id']} v{doc['version']}"}
    found = {lv["id"]: lv for lv in doc.get("levers") or []}
    levers = []
    touched = []
    for lv in rec.get("levers") or []:
        e = found.get(lv.get("id"))
        if e is None:
            levers.append(lv)
            continue
        touched.append(lv["id"])
        levers.append({**lv, "effect": {**(lv.get("effect") or {}),
                                        **measured_effect(e, doc.get("batch"))}})
    if not touched:
        return {"written": None, "skipped": "the version declares none of the swept levers"}
    statuses = {i: found[i]["status"] for i in touched}
    if rec.get("status") != "draft":
        return {"written": None, "deferred": DEFERRED, "version": rec["version"],
                "version_status": rec.get("status"), "levers": statuses}
    from okuro.ai_models.recipes import RECIPE_GROUPS

    groups = {k: rec.get(k) for k in RECIPE_GROUPS if k != "levers"}
    draft = {"module": rec["module"], "model_ref": rec["model_ref"], "runner": rec["runner"],
             **groups, "levers": levers, "version": rec["version"]}
    row = write(draft, created_by=created_by)
    return {"written": {"id": row["id"], "version": row["version"], "mode": "in_place"},
            "levers": statuses}


__all__ = ["DEFERRED", "EFFECT_METRICS", "TERM_CLAIMS", "acts_like", "as_sweep", "build",
           "is_sweep", "measured_effect", "render_markdown", "split_positions", "verdict", "view",
           "write_back"]
