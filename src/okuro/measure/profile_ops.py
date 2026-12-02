# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The L1 probe of Cognitive Profile v2 (`okuro measure run
#   profile-ops`): render six synthetic sources at each slider's pole 1 and
#   pole 5 through the production v2 prompt on the isolated route, measure
#   each slider's directional metric against neutral noise pairs, and write
#   profile_ops_allowlist — a slider pole emits its instruction only once it
#   is proven to move the text.
# index: constants (position kinds, budget) | sources_sha | blockers |
#   prompts | renders (parallel, budget-guarded) | stats (decision rule) |
#   allowlist writer | replay | run | report
# AGENT_HEADER_END -->
"""profile-ops: does each slider instruction move the text it claims to move?

Pre-registered in plan artifact :data:`okuro.measure.definitions.PROFILE_OPS_PREREG`
(v3; v1 = plan 4d1cbf61 with the exploratory run 1, evidence 8c967677;
v2 = plan 724044e2, which produced run 2's renders). The method in one paragraph: for each of the six
sources in :mod:`okuro.measure.profile_ops_sources` (3 en, 3 de), render twice
with no reader instruction (the neutral NOISE PAIR) and once per slider at
value 1 and once at value 5. Every render is the production v2 render:
``compile.translator_system()`` as the system prompt, ``compile.build_prompt``
over ``compile.compile_spec`` with the source's claim ledger and the one
registry instruction, through ``bridge.invoke_isolated`` (capability
``translate``), first pass only (no repair), claim tags stripped. Each slider
is scored on the observable its instruction names
(``peer.profile_v2.metrics.POLE_METRIC``: one metric and expected direction per
pole). Claim positions read the render's claim tags ([[cN]], by ledger kind)
and fall back to the source's anchor regexes.

DECISION RULE, per slider pole. ``base`` = mean of the two neutral values,
``Δ`` = pole value − base, ``e`` = the pole's expected sign. A source counts
when the pole value exists and ``e·Δ > 0``. ``effect`` = mean of ``e·Δ`` over
the sources with a value (signed: a wrong-way source pulls it down).
``noise`` = mean over sources of |neutral₁ − neutral₂| (observed, no floor).
CONTINUOUS metrics: ACTIVE when at least 5 of 6 sources count AND ``effect ≥
3 × noise``. COUNT metrics (``metrics.COUNT_METRICS``): a source counts only
when ``e·Δ`` exceeds that source's own |neutral₁ − neutral₂|; ACTIVE when at
least 5 of 6 sources count. Every allowlist row carries ``prompt_hash`` =
``registry.op_prompt_hash(slider, pole, translator system text)``. A pole the compiler drops for a source (not
applicable) is not rendered there and does not count.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Iterable, Mapping, Optional

from okuro.measure.registry import Outcome, RunContext

#: Position metrics and the ledger claim kinds that anchor them (first kind
#: with a tagged claim in the render wins).
_POSITION_KINDS: dict[str, tuple[str, ...]] = {
    "ask": ("ask", "decision", "deadline"), "why": ("reason",), "example": ("example",),
    "recommendation": ("recommendation",), "risk": ("risk",), "opportunity": ("opportunity",),
}
_POSITION_METRICS = frozenset({"ask_position", "why_position", "example_position",
                               "recommendation_position", "risk_minus_opportunity"})

POLES = (("low", 1), ("high", 5))

#: Corrections to the pre-registered method, printed in every evidence row so
#: a reader of the result sees them beside it (each also in the pinned plan).
METHOD_NOTES: tuple[str, ...] = (
    "prereg v4 corrects the Certainty observable: caveat_inline counts hedges only in "
    "statements, not in a question or an ask (v3 counted the modal of a polite ask — "
    "\"Could you confirm …\" — as uncertainty; live COMPOSE finding D3).",
    "rows are hashed over compile.contract_text() — the system prompt plus the render "
    "template's fixed wording — so a template change makes them stale.",
)
MIN_CORRECT = 5
MIN_RATIO = 3.0
MAX_CALLS = 400
MAX_COST_USD = 25.0
WORKERS = 4
CAPABILITY = "translate"

#: sha256 of the probe sources as pinned by the pre-registration. A source
#: edited after the pin is a different method: the run is blocked.
SOURCES_SHA = "e2f74d5341b44953f4a35b05ecf5a7d9d5a474c2e860dcd9987bdad87e851d7e"


# ── inputs ──────────────────────────────────────────────────────────────

def _sources():
    from okuro.measure.profile_ops_sources import SOURCES

    return SOURCES


def sources_sha(sources: Optional[Iterable[Any]] = None) -> str:
    """Content hash of the probe sources: id, language, text, anchors, lexicon."""
    rows = [{"id": s.id, "lang": s.lang, "text": s.text, "anchors": dict(s.anchors),
             "lexicon": list(s.lexicon)} for s in (sources or _sources())]
    return hashlib.sha256(json.dumps(rows, sort_keys=True, ensure_ascii=False)
                          .encode("utf-8")).hexdigest()


def _registry():
    from okuro.peer.profile_v2 import registry

    return registry


def _compile():
    from okuro.peer.profile_v2 import compile as compile_

    return compile_


def blockers() -> list[str]:
    """Every reason the probe cannot run now, precise enough to act on."""
    out: list[str] = []
    try:
        reg = _registry()
        from okuro.peer.profile_v2.metrics import POLE_METRIC

        missing = sorted(set(reg.slider_keys()) - set(POLE_METRIC))
        if missing:
            out.append(f"registry sliders without a probe metric: {', '.join(missing)}")
        if not hasattr(reg, "op_prompt_hash"):
            out.append("registry has no op_prompt_hash() — merge X2a's branch (ad0cac9a7+)")
    except ImportError as e:
        out.append(f"peer.profile_v2.registry not importable ({e}) — merge X2a's branch")
    try:
        c = _compile()
        for fn in ("translator_system", "contract_text", "compile_spec", "build_prompt",
                   "strip_tags"):
            if not hasattr(c, fn):
                out.append(f"peer.profile_v2.compile has no {fn}() — merge X2b's branch")
    except ImportError as e:
        out.append(f"peer.profile_v2.compile not importable ({e}) — merge X2b's branch")
    got = sources_sha()
    if got != SOURCES_SHA:
        out.append(f"probe sources changed after the pin (sha256 {got[:12]} != "
                   f"{SOURCES_SHA[:12]}) — a new method needs a new pre-registration")
    try:
        from okuro.bridge.config import get_provider
        from okuro.bridge.providers import resolve_provider

        pid, _ = resolve_provider(CAPABILITY, None, None)
        if not (get_provider(pid) or {}).get("tool_flags"):
            out.append(f"capability {CAPABILITY!r} routes to {pid}, which cannot strip the "
                       "owner's context (no tool_flags) — the probe measures the isolated route")
    except Exception as e:  # noqa: BLE001 — no route is a blocker, not a crash
        out.append(f"no route for capability {CAPABILITY!r}: {e}")
    return out


# ── prompts ─────────────────────────────────────────────────────────────

def plan_renders(ledgers: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Every render the run makes, in a stable order, with its prompt — or the
    compiler's reason when it drops the instruction for that source."""
    reg, c = _registry(), _compile()
    system = c.translator_system()
    plans: list[dict[str, Any]] = []
    for s in _sources():
        ledger = ledgers[s.id]
        for rep in (1, 2):
            spec = c.compile_spec(s.text, ledger)
            plans.append({"source": s.id, "slider": None, "pole": f"neutral{rep}",
                          "system": system, "prompt": c.build_prompt(spec, s.text)})
        for key in reg.slider_keys():
            for pole, value in POLES:
                text = reg.instruction_for(key, value)
                spec = c.compile_spec(s.text, ledger, ops=[{"key": key, "instruction": text}])
                applied = [o for o in spec.get("ops") or [] if o.get("key") == key]
                row = {"source": s.id, "slider": key, "pole": pole, "value": value,
                       "instruction": text}
                if not applied:
                    why = next((d for d in spec.get("dropped") or [] if d.get("key") == key), {})
                    row["dropped"] = f"{why.get('reason', 'dropped')}: {why.get('detail', '')}".strip(": ")
                else:
                    row.update(system=system, prompt=c.build_prompt(spec, s.text))
                plans.append(row)
    return plans


def build_ledgers(*, use_llm: bool = True) -> dict[str, dict[str, Any]]:
    """The claim ledger per source, as production builds it (one cached
    extraction per source)."""
    from okuro.peer.profile_v2.ledger import build_ledger

    return {s.id: build_ledger(s.text, use_llm=use_llm) for s in _sources()}


# ── renders ─────────────────────────────────────────────────────────────

class Budget:
    """Calls and dollars, shared by the worker threads. A call that would
    start past either bound is not made; the run says so."""

    def __init__(self, max_calls: int = MAX_CALLS, max_cost: float = MAX_COST_USD):
        self.max_calls, self.max_cost = max_calls, max_cost
        self.calls, self.cost = 0, 0.0
        self.exhausted = ""
        self._lock = threading.Lock()

    def take(self) -> bool:
        with self._lock:
            if self.calls >= self.max_calls:
                self.exhausted = f"call budget {self.max_calls} reached"
            elif self.cost >= self.max_cost:
                self.exhausted = f"cost budget ${self.max_cost:.2f} reached"
            else:
                self.calls += 1
                return True
            return False

    def spend(self, usd: Optional[float]) -> None:
        with self._lock:
            self.cost += float(usd or 0.0)


def _render_one(plan: dict[str, Any], budget: Budget, call: Callable[..., dict]) -> dict[str, Any]:
    out = {k: plan.get(k) for k in ("source", "slider", "pole", "value", "dropped")}
    if plan.get("dropped"):
        return out
    from okuro.peer.profile_v2.compile import strip_tags

    for attempt in (1, 2):
        if not budget.take():
            out["error"] = budget.exhausted
            return out
        r = call(plan["prompt"], system_prompt=plan["system"], capability=CAPABILITY,
                 timeout=300)
        usage = r.get("usage") or {}
        budget.spend(usage.get("cost_usd"))
        out.update(attempts=attempt, model=usage.get("model_resolved") or r.get("model"),
                   cost_usd=usage.get("cost_usd"), output_tokens=usage.get("output_tokens"),
                   input_tokens=sum(int(usage.get(k) or 0) for k in (
                       "input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")),
                   duration=r.get("duration"), isolation=r.get("isolation"))
        if r.get("success") and (r.get("output") or "").strip():
            out["raw"] = r["output"]
            out["output"] = strip_tags(r["output"])
            out.pop("error", None)
            return out
        out["error"] = r.get("error") or "empty output"
    return out


def render_all(plans: list[dict[str, Any]], *, budget: Budget,
               call: Optional[Callable[..., dict]] = None,
               workers: int = WORKERS) -> list[dict[str, Any]]:
    if call is None:
        from okuro.bridge.isolated import invoke_isolated as call
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        return list(pool.map(lambda p: _render_one(p, budget, call), plans))


# ── the decision rule ───────────────────────────────────────────────────

_TAG_AFTER_STOP = re.compile(r"([.!?…])[ \t]*(\[\[[^\]]+\]\](?:[ \t]*\[\[[^\]]+\]\])*)")


def _tagged_text(raw: str) -> str:
    """Claim tags moved inside the sentence they follow, so a tag never forms
    a sentence unit of its own: "… Friday. [[c2]]" → "… Friday [[c2]]."."""
    return _TAG_AFTER_STOP.sub(lambda m: f" {m.group(2).strip()}{m.group(1)}", raw or "")


def _anchors(render: Mapping[str, Any], source, claims: list[Mapping[str, Any]]) -> dict[str, Any]:
    """Per claim kind: a regex on the render's claim tags when the render tagged
    a claim of that kind, else the source's own anchor regex."""
    raw = render.get("raw") or ""
    out: dict[str, Any] = {**dict(source.anchors), "lexicon": list(source.lexicon)}
    for key, kinds in _POSITION_KINDS.items():
        for kind in kinds:
            ids = [c["id"] for c in claims if c.get("kind") == kind]
            hit = [i for i in ids if re.search(rf"\[\[[^\]]*\b{re.escape(i)}\b", raw)]
            if hit:
                out[key] = r"\[\[[^\]]*\b(?:" + "|".join(map(re.escape, hit)) + r")\b"
                break
    return out


def _metric(metric_id: str, render: Optional[Mapping[str, Any]], source,
            claims: list[Mapping[str, Any]] = ()) -> Optional[float]:
    if not render or not render.get("output"):
        return None
    from okuro.peer.profile_v2 import metrics as M

    if metric_id in _POSITION_METRICS and render.get("raw"):
        text, anchors = _tagged_text(render["raw"]), _anchors(render, source, list(claims))
    else:
        text, anchors = render["output"], {**dict(source.anchors), "lexicon": list(source.lexicon)}
    return M.measure(metric_id, text, source.text, anchors, source.lang)


def score(renders: list[dict[str, Any]],
          claims: Optional[Mapping[str, list[Mapping[str, Any]]]] = None) -> list[dict[str, Any]]:
    """Per slider pole: per-source Δ, sources in the right direction, effect,
    noise, ratio, and the verdict. Deterministic in the stored renders.
    ``claims`` = {source id: [{id, kind}]} from the ledgers (claim tags)."""
    from okuro.peer.profile_v2.metrics import COUNT_METRICS, POLE_METRIC

    srcs = {s.id: s for s in _sources()}
    claims = claims or {}
    by = {(r["source"], r["slider"], r["pole"]): r for r in renders}
    rows: list[dict[str, Any]] = []
    for key in _registry().slider_keys():
        for pole, value in POLES:
            if pole not in POLE_METRIC.get(key, {}):
                rows.append({"slider": key, "pole": pole, "value": value, "metric": None,
                             "expected_sign": None, "correct": 0, "of": len(srcs),
                             "effect": None, "mean_abs_delta": None, "noise": None,
                             "rule": None, "ratio": None, "measured": False,
                             "active": False, "not_measured_because": "no text metric (deck lever)",
                             "per_source": []})
                continue
            metric, e = POLE_METRIC[key][pole]
            counts = metric in COUNT_METRICS
            per: list[dict[str, Any]] = []
            noises: list[float] = []
            for sid, s in srcs.items():
                cl = claims.get(sid) or []
                n = [_metric(metric, by.get((sid, None, f"neutral{i}")), s, cl) for i in (1, 2)]
                have = [x for x in n if x is not None]
                base = sum(have) / len(have) if have else None
                spread = abs(have[0] - have[1]) if len(have) == 2 else 0.0
                if len(have) == 2:
                    noises.append(spread)
                r = by.get((sid, key, pole)) or {}
                v = _metric(metric, r, s, cl)
                d = (v - base) if (v is not None and base is not None) else None
                # Counts: the move must beat this source's own neutral spread.
                need = spread if counts else 0.0
                per.append({"source": sid, "base": None if base is None else round(base, 3),
                            "value": v, "delta": None if d is None else round(d, 3),
                            "spread": round(spread, 3),
                            "correct": d is not None and e * d > need,
                            "dropped": r.get("dropped"), "error": r.get("error")})
            directional = [e * p["delta"] for p in per if p["delta"] is not None]
            effect = sum(directional) / len(directional) if directional else None
            noise = sum(noises) / len(noises) if noises else None
            ratio = (effect / noise) if (effect is not None and noise) else None
            n_ok = sum(1 for p in per if p["correct"])
            measured = any(p["delta"] is not None for p in per)
            if counts:
                active = measured and n_ok >= MIN_CORRECT
            else:
                active = (measured and n_ok >= MIN_CORRECT and effect is not None and effect > 0
                          and effect >= MIN_RATIO * (noise or 0.0))
            reasons = sorted({p["dropped"] for p in per if p["dropped"]})
            rows.append({
                "slider": key, "pole": pole, "value": value, "metric": metric,
                "expected_sign": e, "correct": n_ok, "of": len(per),
                "effect": None if effect is None else round(effect, 3),
                "mean_abs_delta": (round(sum(abs(p["delta"]) for p in per if p["delta"] is not None)
                                         / len(directional), 3) if directional else None),
                "noise": None if noise is None else round(noise, 3),
                "rule": "count: beat own neutral spread on >=5/6" if counts
                        else "continuous: >=5/6 and effect >= 3x noise",
                "ratio": None if ratio is None else round(ratio, 2),
                "measured": measured,
                "active": bool(active),
                "not_measured_because": (reasons[0] if (not measured and reasons) else None),
                "per_source": per,
            })
    return rows


def guarantees(renders: list[dict[str, Any]]) -> dict[str, Any]:
    """Fidelity of every pole render — reported, not gating (that is L2's job)."""
    from okuro.peer.profile_v2 import metrics as M

    srcs = {s.id: s for s in _sources()}
    out: dict[str, Any] = {}
    for r in renders:
        if not r.get("output"):
            continue
        s = srcs[r["source"]]
        k = f"{r['slider'] or 'neutral'}:{r['pole'] if r['slider'] else 'pair'}"
        g = out.setdefault(k, {"renders": 0, "retention_min": 1.0, "retention_sum": 0.0,
                               "with_new_numbers": 0, "framing_both": 0})
        ret = M.number_retention(s.text, r["output"], s.lang)
        g["renders"] += 1
        g["retention_sum"] += ret
        g["retention_min"] = min(g["retention_min"], ret)
        g["with_new_numbers"] += bool(M.new_numbers(s.text, r["output"], s.lang))
        g["framing_both"] += bool(M.measure("both_framing_sides", r["output"], s.text,
                                            dict(s.anchors), s.lang))
    for g in out.values():
        g["retention_mean"] = round(g.pop("retention_sum") / g["renders"], 3)
        g["retention_min"] = round(g["retention_min"], 3)
    return out


# ── the allowlist ───────────────────────────────────────────────────────

def write_allowlist(rows: list[dict[str, Any]], *, run_id: str, measured_at: str,
                    system_text: str, db=None) -> tuple[bool, str]:
    """Upsert one row per MEASURED slider pole, each with the prompt_hash of
    the system text it was measured under (``registry.op_prompt_hash``: select
    reads a row whose hash no longer matches as stale). ``(written, why_not)``
    — an un-migrated DB is reported, never raised: the evidence keeps the rows
    and ``--opt replay=<evidence id>`` writes them later."""
    from okuro.db import get_db

    db = db or get_db()
    try:
        db.fetchall("SELECT prompt_hash FROM profile_ops_allowlist LIMIT 1")
    except Exception as e:  # noqa: BLE001
        return False, (f"table profile_ops_allowlist (with prompt_hash) absent in this DB "
                       f"({e}) — migration 232 not applied")
    reg = _registry()
    n = 0
    for r in rows:
        if not r["measured"]:
            continue
        db.execute(
            "INSERT OR REPLACE INTO profile_ops_allowlist (slider_key, pole, active, "
            "effect_ratio, noise, measured_at, run_id, prompt_hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (r["slider"], r["pole"], int(r["active"]), r["ratio"], r["noise"],
             measured_at, run_id, reg.op_prompt_hash(r["slider"], r["pole"], system_text)))
        n += 1
    db.conn.commit()
    return True, f"{n} rows"


# ── replay ──────────────────────────────────────────────────────────────

_DATA_BLOCK = re.compile(r"## Data \(JSON\)\s*```json\s*(\{.*\})\s*```", re.DOTALL)


def load_replay(evidence_id: str, fetch: Optional[Callable] = None) -> dict[str, Any]:
    """The data block of an earlier profile-ops evidence row."""
    if fetch is None:
        from okuro.sense.artifacts import artifact_get as fetch
    art = fetch(evidence_id) or {}
    m = _DATA_BLOCK.search(art.get("body") or "")
    if not m:
        raise ValueError(f"evidence {evidence_id} has no data block")
    data = json.loads(m.group(1))
    if not data.get("renders"):
        raise ValueError(f"evidence {evidence_id} carries no renders")
    return data


# ── run ─────────────────────────────────────────────────────────────────

def run(ctx: RunContext, *, call: Optional[Callable[..., dict]] = None,
        ledgers: Optional[dict[str, dict[str, Any]]] = None, db=None) -> Outcome:
    measured_at = ctx.now.strftime("%Y-%m-%dT%H:%M:%SZ")
    replay = ctx.options.get("replay")
    meta: dict[str, Any] = {"sources_sha": sources_sha()}
    reg = _registry()
    meta["instructions_sha"] = hashlib.sha256(json.dumps(
        {k: dict(reg.slider_spec(k).instructions) for k in reg.slider_keys()},
        sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    # What the rows are measured UNDER: the system text and the render
    # template's fixed wording (compile.contract_text) — select hashes the same.
    system_text = _compile().contract_text()
    meta["system_sha"] = hashlib.sha256(system_text.encode()).hexdigest()
    # ...and the system prompt alone, the part the model receives as such.
    meta["translator_system_sha"] = hashlib.sha256(
        _compile().translator_system().encode()).hexdigest()

    if replay:
        data = load_replay(replay)
        # The rows must describe what was MEASURED: the stored renders were made
        # under the stored system text and instruction texts.
        if data.get("instructions_sha") != meta["instructions_sha"]:
            raise ValueError(f"replay refused: the registry instruction texts changed since "
                             f"{replay} was measured — re-run the probe")
        system_text = data.get("system_text") or (
            system_text if data.get("system_sha") == meta["system_sha"] else None)
        if system_text is None:
            raise ValueError(f"replay refused: the translator system prompt changed since "
                             f"{replay} was measured and the evidence does not carry its text "
                             "— re-run the probe")
        meta["system_sha"] = hashlib.sha256(system_text.encode()).hexdigest()
        renders = data["renders"]
        claims = data.get("claims") or {}
        run_id = f"replay-{data.get('run_id', replay)}"
        budget = Budget()
        meta["replay_of"] = replay
        ledger_info = data.get("ledgers")
    else:
        run_id = uuid.uuid4().hex[:12]
        if ctx.dry_run:
            led = ledgers or build_ledgers(use_llm=False)
        else:
            led = ledgers or build_ledgers(use_llm=True)
        plans = plan_renders(led)
        ledger_info = {sid: {"kinds": sorted({c.get("kind") for c in l.get("claims") or []}
                                             - {None}),
                             "partial": l.get("partial"), "error": l.get("error")}
                       for sid, l in led.items()}
        claims = {sid: [{"id": c.get("id"), "kind": c.get("kind")}
                        for c in l.get("claims") or [] if c.get("source") != "atom"]
                  for sid, l in led.items()}
        if ctx.dry_run:
            calls = sum(1 for p in plans if not p.get("dropped"))
            dropped = sorted({(p["slider"], p["dropped"]) for p in plans if p.get("dropped")})
            body = (f"DRY RUN — {calls} renders planned (+ up to {calls} retries, budget "
                    f"{MAX_CALLS} calls / ${MAX_COST_USD:.0f}); ledgers built WITHOUT the model, "
                    f"so applicability drops may differ from a real run.\n\n"
                    + "\n".join(f"- dropped {k}: {why}" for k, why in dropped)
                    + "\n\n## Sample render prompt\n\n```\n"
                    + next(p for p in plans if p.get("prompt") and p["slider"])["prompt"]
                    + "\n```")
            return Outcome(verdict=f"dry run: {calls} renders planned", summary=body[:300],
                           body=body, data={"planned": calls, **meta})
        # --opt max_calls / max_cost: what is LEFT of a campaign's budget. The
        # ledger extractions above were model calls too and count against it.
        budget = Budget(int(ctx.options.get("max_calls", MAX_CALLS)),
                        float(ctx.options.get("max_cost", MAX_COST_USD)))
        if ledgers is None:
            budget.calls = len(led)
        renders = render_all(plans, budget=budget, call=call)
        meta["budget_exhausted"] = budget.exhausted or None

    rows = score(renders, claims)
    written, why = write_allowlist(rows, run_id=run_id, measured_at=measured_at,
                                   system_text=system_text, db=db)
    active = [f"{r['slider']}:{r['pole']}" for r in rows if r["active"]]
    measured = [r for r in rows if r["measured"]]
    calls = sum(int(r.get("attempts") or 0) for r in renders)
    cost = round(sum(float(r.get("cost_usd") or 0) for r in renders), 4)
    models = sorted({r.get("model") for r in renders if r.get("model")})
    honoured = sorted({str((r.get("isolation") or {}).get("honoured")) for r in renders
                       if r.get("output")})
    verdict = (f"{len(active)} of {len(measured)} measured slider poles active"
               + ("" if written else " (allowlist NOT written)"))
    # A replay re-scores stored renders: their calls and cost belong to the
    # run that made them, and this run made none.
    meta["new_model_calls"] = 0 if replay else calls
    data = {"run_id": run_id, "measured_at": measured_at, **meta, "calls": calls,
            "cost_usd": cost, "models": models, "isolation_honoured": honoured,
            "allowlist_written": written, "allowlist_note": why, "ledgers": ledger_info,
            "claims": claims, "system_text": system_text,
            "prompt_hashes": {f"{r['slider']}:{r['pole']}": reg.op_prompt_hash(
                r["slider"], r["pole"], system_text) for r in rows if r["measured"]},
            "rule": {"min_correct": MIN_CORRECT, "min_ratio": MIN_RATIO,
                     "count_metrics": sorted(_count_metrics()),
                     "pole_metric": _pole_metric_table()},
            "stats": [{k: v for k, v in r.items() if k != "per_source"} | {
                "per_source": [{k: p[k] for k in ("source", "base", "value", "delta", "correct")}
                               for p in r["per_source"]]} for r in rows],
            "guarantees": guarantees(renders), "renders": renders}
    return Outcome(verdict=verdict, summary=_summary(rows, calls, cost, written, why,
                                                     replay_of=meta.get("replay_of")),
                   body=report(rows, calls=calls, cost=cost, models=models, written=written,
                               why=why, meta=data), data=data)


def _count_metrics() -> frozenset[str]:
    from okuro.peer.profile_v2.metrics import COUNT_METRICS

    return COUNT_METRICS


def _pole_metric_table() -> dict[str, Any]:
    from okuro.peer.profile_v2.metrics import POLE_METRIC

    return {k: {p: list(v) for p, v in poles.items()} for k, poles in POLE_METRIC.items()}


def _tally(calls: int, cost: float, replay_of: Optional[str]) -> str:
    """What this run spent. A replay spent nothing: the count and the cost are
    the stored run's, and the line says so."""
    if replay_of:
        return (f"Replayed {calls} stored renders of {replay_of}, 0 new model calls "
                f"(the stored run cost ${cost:.2f})")
    return f"{calls} model calls, ${cost:.2f}"


def _summary(rows, calls, cost, written, why, replay_of: Optional[str] = None) -> str:
    act = ", ".join(f"{r['slider']} {r['pole']}" for r in rows if r["active"]) or "none"
    return (f"{_tally(calls, cost, replay_of)}. Active: {act}. "
            f"Allowlist {'written' if written else 'NOT written: ' + why}.")


def report(rows: list[dict[str, Any]], *, calls: int, cost: float, models: list[str],
           written: bool, why: str, meta: Mapping[str, Any]) -> str:
    lines = [
        "## Allowlist",
        "",
        f"{_tally(calls, cost, meta.get('replay_of'))} · models {', '.join(models) or '—'} · "
        f"isolation honoured {', '.join(meta.get('isolation_honoured') or []) or '—'} · "
        f"allowlist {'written (' + why + ')' if written else 'NOT written — ' + why}"
        + (f" · budget: {meta['budget_exhausted']}" if meta.get("budget_exhausted") else ""),
        "",
        f"Rule: continuous metrics — active when ≥{MIN_CORRECT}/6 sources move the expected "
        f"way AND effect ≥ {MIN_RATIO:g} × observed noise. Count metrics — active when on "
        f"≥{MIN_CORRECT}/6 sources the move beats that source's own neutral spread.",
        *[f"Method note: {n}" for n in METHOD_NOTES],
        "",
        "| slider | pole | metric (class) | right way | effect | mean abs Δ | noise | ratio | active |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        if not r["measured"]:
            lines.append(f"| {r['slider']} | {r['pole']} | {r['metric']} | — | — | — | — | — | "
                         f"not measured: {r['not_measured_because'] or 'no renders'} |")
            continue
        noise = "—" if r["noise"] is None else f"{r['noise']:g}"
        ratio = "∞" if r["ratio"] is None and (r["effect"] or 0) > 0 else (
            "—" if r["ratio"] is None else f"{r['ratio']:g}")
        cls = "count" if (r["rule"] or "").startswith("count") else "cont."
        lines.append(
            f"| {r['slider']} | {r['pole']} | {r['metric']} ({cls}) | {r['correct']}/{r['of']} | "
            f"{r['effect']:+g} | {r['mean_abs_delta']:g} | {noise} | "
            f"{ratio} | {'**yes**' if r['active'] else 'no'} |")
    lines += ["", "## Per source (value at the pole · neutral base)", "",
              "| slider | pole | " + " | ".join(s.id for s in _sources()) + " |",
              "|---|---|" + "---|" * len(_sources())]
    for r in rows:
        if not r["measured"]:
            continue
        cells = []
        for p in r["per_source"]:
            if p["delta"] is None:
                cells.append("dropped" if p["dropped"] else ("error" if p["error"] else "n/a"))
            else:
                cells.append(f"{p['value']:g} · {p['base']:g}{'' if p['correct'] else ' ✗'}")
        lines.append(f"| {r['slider']} | {r['pole']} | " + " | ".join(cells) + " |")
    lines += ["", "## Fidelity of the renders (reported, not gating)", "",
              "| render | n | number retention mean / min | with a new number | both framing sides |",
              "|---|---|---|---|---|"]
    for k, g in sorted(meta["guarantees"].items()):
        lines.append(f"| {k} | {g['renders']} | {g['retention_mean']:g} / {g['retention_min']:g} | "
                     f"{g['with_new_numbers']} | {g['framing_both']} |")
    lines += ["", "## Claim ledgers", ""]
    for sid, info in (meta.get("ledgers") or {}).items():
        lines.append(f"- {sid}: kinds {', '.join(info.get('kinds') or []) or '—'}"
                     + (" (partial)" if info.get("partial") else "")
                     + (f" — {info['error']}" if info.get("error") else ""))
    lines += ["", f"Run {meta['run_id']} · sources {meta['sources_sha'][:12]} · instructions "
              f"{meta['instructions_sha'][:12]} · contract {meta['system_sha'][:12]}"
              + (f" · system prompt {meta['translator_system_sha'][:12]}"
                 if meta.get("translator_system_sha") else "")
              + (f" · replay of {meta['replay_of']}" if meta.get("replay_of") else "")]
    return "\n".join(lines)


__all__ = ["Budget", "blockers", "build_ledgers", "guarantees",
           "load_replay", "plan_renders", "render_all", "report", "run", "score",
           "sources_sha", "write_allowlist"]
