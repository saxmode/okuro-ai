# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Typed DECISIONS from a local decision model (the Jev / System One
#          shape): a state plus named questions — choice / noul / score — in,
#          a calibrated probability per option out. One prefill per question:
#          the model's own chat template renders the prompt, the engine returns
#          the raw next-token log-probabilities, and the option LETTERS are read
#          off them and softmaxed at the protocol's temperature. Nothing is
#          generated, so nothing can be parsed wrong.
# index:
#   constants / class DecideError
#   PROTOCOLS              (data: how each model family was trained to be asked)
#   def option_label / _options / render_messages
#   def read_letters       (llama-server /apply-template + /completion n_probs)
#   def answer_from_probs  (Jev wire answer: choice / noul / score)
#   def decide             (one request, every question, tournament > max letters)
#   def protocol_for_source / decision_block / enable_bundle
#   def decision_checks    (activation proof for capability "decide")
# AGENT_HEADER_END -->
"""Local typed decisions.

A *decision model* is an LLM fine-tuned so that ONE position — the token right
after the chat template's generation prompt — carries the answer as a letter.
Asking it is a single prefill: no sampling, no free text, no parser. What
differs between model families is only how the question was rendered during
training and which temperature calibrates the letter logits; both are DATA in
:data:`PROTOCOLS`, keyed by the ``protocol`` a bundle names in
``bundle.prompting["decision"]``. Adding a family is a new entry, not new code.

Wire shape (TypeSafe's ``/v1/systemone``, which every open reproduction copies)::

    {"state": <str | json>,
     "questions": {"route": {"type": "choice", "instructions": "...",
                             "criteria": {"billing": "...", "support": null}},
                   "urgent": {"type": "noul", "instructions": "..."},
                   "level": {"type": "score", "instructions": "...",
                             "criteria": ["low", "mid", "high"]}}}

Answer per question: ``choice`` → ``{choice, confidence, probabilities}``;
``noul`` → ``{noul: P(true)}``; ``score`` → ``{score: expected level index,
confidence, probabilities, legend}``. Confidence is the chance-corrected top
probability ``(p_max − 1/n) / (1 − 1/n)``.

The readout uses llama-server's raw ``top_logprobs`` (pre-sampling; measured
2026-10-01: ``logit_bias`` does NOT move them), so a letter the engine did not
list among the top ``n_probs`` tokens gets the smallest listed log-probability
as an upper bound, and ``coverage`` reports how much of the option mass was
actually observed.
"""

from __future__ import annotations

import json
import math
import time
from typing import Any, Callable, Optional

CHOICE, NOUL, SCORE = "choice", "noul", "score"
QUESTION_TYPES = (CHOICE, NOUL, SCORE)
#: Letters read in one pass. A..Z are single tokens in every tokenizer okuro
#: has met; more options run as a tournament of blocks of this size.
MAX_ONE_PASS = 26
_TOURNAMENT_KEEP = 2
#: Serving context of a decide bundle. A decision reads one state; the families
#: here were trained on <= 12k-token prompts, and every token of context beyond
#: what is used is VRAM held for nothing (measured: an Eikos Q8_0 activated as a
#: chat model at ctx 131072 held 37.6 GB on one card).
DECIDE_CTX = 16384
_MIN_N_PROBS = 64
_MAX_N_PROBS = 400

_Post = Callable[..., dict]


class DecideError(ValueError):
    """A request the decision core cannot ask (bad shape, unknown protocol)."""


# ---------------------------------------------------------------------------
# Protocols — how each family was trained to be asked. Data, not code.
# ---------------------------------------------------------------------------

#: ``style`` picks the renderer; ``temperatures`` calibrates the letter logits
#: per question type; ``noul_order`` is the option order of a yes/no question;
#: ``sources`` names the upstream repos that use this protocol, so a pulled
#: bundle is recognised without a hand-set flag.
PROTOCOLS: dict[str, dict] = {
    # frontier-infra/jebadiah-*: AINode's /v1/decide rendering (prompt_contract
    # commit e5c08938), temperatures.json "mixed" fit of 2026-09-26.
    "ainode-v1": {
        "style": "ainode",
        "system": ("You are a decision function. Answer with the single letter "
                   "of the best option and nothing else."),
        "answer_instruction": "Answer with the label of one option and nothing else.",
        "noul_order": ["true", "false"],
        "temperatures": {CHOICE: 1.2321, NOUL: 1.297, SCORE: 0.7558},
        "sources": ["frontier-infra/jebadiah-27b", "frontier-infra/jebadiah-9b-v2",
                    "frontier-infra/jebadiah-4b-v2"],
    },
    # caiovicentino1/Eikos-*: decision_core.py PROMPT_STYLE=semif, calib.json T=1.
    "eikos-semif-v1": {
        "style": "semif",
        "system": ("Apply the supplied criterion to the supplied evidence. Choose exactly one "
                   "listed option. Respond with only its uppercase letter, with no "
                   "explanation or reasoning."),
        "noul_order": ["true", "false"],
        "temperatures": {CHOICE: 1.0, NOUL: 1.0, SCORE: 1.0},
        "sources": ["caiovicentino1/Eikos-27B", "caiovicentino1/Eikos-27B-FP8",
                    "mradermacher/Eikos-27B-GGUF", "caiovicentino1/Eikos-4B"],
    },
}


def option_label(index: int) -> str:
    """0 → A … 25 → Z, 26 → AA (bijective base 26)."""
    n, out = index + 1, ""
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out = chr(65 + rem) + out
    return out


def serialize_state(state: Any) -> str:
    if state is None:
        return ""
    if isinstance(state, str):
        return state
    return json.dumps(state, separators=(",", ":"), sort_keys=True, ensure_ascii=False)


def _flat(text: Any) -> str:
    return " ".join(str(text).split()) if text is not None else ""


def _options(key: str, q: dict, protocol: dict) -> tuple[list[str], list[tuple[str, str]]]:
    """``(names, [(name, description)])`` in display order.

    ``names`` is what each option answers to on the wire: a choice key, the
    noul side (``true``/``false``), or a score level's index as a string.
    """
    if not isinstance(q, dict):
        raise DecideError(f"question '{key}' must be an object")
    kind = q.get("type")
    if kind not in QUESTION_TYPES:
        raise DecideError(f"question '{key}': type must be one of {', '.join(QUESTION_TYPES)}")
    if not str(q.get("instructions") or "").strip():
        raise DecideError(f"question '{key}' needs a non-empty 'instructions'")
    crit = q.get("criteria")
    if kind == NOUL:
        crit = crit if isinstance(crit, dict) else {}
        names = list(protocol.get("noul_order") or ["true", "false"])
        return names, [(n, _flat(crit.get(n))) for n in names]
    if kind == SCORE:
        if isinstance(crit, list) and len(crit) >= 2:
            levels = [(str(c), "") for c in crit]
        elif isinstance(crit, dict) and len(crit) >= 2:
            levels = [(str(k), _flat(v)) for k, v in crit.items()]
        else:
            raise DecideError(f"question '{key}': a score needs >= 2 ordered levels in 'criteria'")
        return [str(i) for i in range(len(levels))], levels
    if isinstance(crit, dict):
        pairs = [(str(k), _flat(v)) for k, v in crit.items()]
    elif isinstance(crit, list):
        pairs = [(str(c), "") for c in crit]
    else:
        pairs = [(str(c), "") for c in (q.get("options") or [])]
    if len(pairs) < 2:
        raise DecideError(f"question '{key}': a choice needs >= 2 options in 'criteria'")
    if len({n for n, _ in pairs}) != len(pairs):
        raise DecideError(f"question '{key}': option names must be distinct")
    return [n for n, _ in pairs], pairs


def render_messages(protocol: dict, state: Any, q: dict,
                    shown: list[tuple[str, str]]) -> list[dict]:
    """The chat messages for one question, exactly as the family was trained."""
    style = protocol["style"]
    question = str(q.get("instructions") or "").strip()
    if style == "ainode":
        lines = ["STATE:", serialize_state(state), "", f"QUESTION: {question}", "", "OPTIONS:"]
        for i, (name, desc) in enumerate(shown):
            lines.append(f"{option_label(i)}. {name}: {desc}" if desc else f"{option_label(i)}. {name}")
        lines += ["", protocol["answer_instruction"]]
        return [{"role": "system", "content": protocol["system"]},
                {"role": "user", "content": "\n".join(lines)}]
    if style == "semif":
        # decision_core.py (Eikos): a score level shows as "<index>: <level>",
        # a yes/no side as "true: <desc or yes>" / "false: <desc or no>".
        kind = q.get("type")
        if kind == SCORE and isinstance(q.get("criteria"), dict):
            lines = [f"{name}: {desc or name}" for name, desc in shown]
        elif kind == SCORE:
            lines = [f"{i}: {name}" for i, (name, _desc) in enumerate(shown)]
        elif kind == NOUL:
            lines = [f"{name}: {desc or ('yes' if name == 'true' else 'no')}" for name, desc in shown]
        else:
            lines = [f"{name}: {desc or name}" for name, desc in shown]
        payload = {"evidence": state, "criterion": question,
                   "options": [{"letter": option_label(i), "description": text}
                               for i, text in enumerate(lines)]}
        return [{"role": "system", "content": protocol["system"]},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]
    raise DecideError(f"unknown protocol style {style!r}")


# ---------------------------------------------------------------------------
# Engine readout
# ---------------------------------------------------------------------------

def _default_post(url: str, body: dict, timeout: float = 120.0) -> dict:
    import httpx

    try:
        r = httpx.post(url, json=body, timeout=timeout)
    except httpx.HTTPError as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}
    if r.status_code >= 400:
        return {"error": f"HTTP {r.status_code}: {r.text[:300]}"}
    try:
        return r.json()
    except ValueError:
        return {"error": "engine answered non-JSON"}


def read_letters(endpoint: str, messages: list[dict], letters: list[str], *,
                 post: Optional[_Post] = None) -> dict:
    """Raw log-probability of each letter at the answer position.

    Two engine calls: ``/apply-template`` renders the model's OWN chat template
    with thinking off (so a model okuro never met is asked in its own format),
    then ``/completion`` with ``n_predict=1`` returns the top log-probabilities.
    ``cache_prompt`` lets questions about one state share the prefill.
    """
    post = post or _default_post
    base = endpoint.rstrip("/")
    tpl = post(f"{base}/apply-template", {"messages": messages,
                                          "chat_template_kwargs": {"enable_thinking": False}})
    if "error" in tpl or not isinstance(tpl.get("prompt"), str):
        raise RuntimeError(f"apply-template failed: {tpl.get('error') or tpl}")
    n_probs = max(_MIN_N_PROBS, min(_MAX_N_PROBS, 8 * len(letters)))
    res = post(f"{base}/completion", {"prompt": tpl["prompt"], "n_predict": 1, "temperature": 0,
                                      "n_probs": n_probs, "cache_prompt": True})
    if "error" in res:
        raise RuntimeError(f"completion failed: {res['error']}")
    probs = res.get("completion_probabilities") or []
    top = (probs[0].get("top_logprobs") if probs else None) or []
    seen: dict[str, float] = {}
    for t in top:
        tok = str(t.get("token", ""))
        if tok in letters and tok not in seen:
            seen[tok] = float(t["logprob"])
    floor = min((float(t["logprob"]) for t in top), default=-30.0)
    timings = res.get("timings") or {}
    return {"logprobs": [seen.get(L, floor) for L in letters],
            "observed": [L in seen for L in letters],
            "prompt_tokens": timings.get("prompt_n"), "cached_tokens": timings.get("cache_n"),
            "prompt_ms": timings.get("prompt_ms")}


def _softmax(xs: list[float]) -> list[float]:
    m = max(xs)
    e = [math.exp(x - m) for x in xs]
    z = sum(e)
    return [v / z for v in e]


def answer_from_probs(q: dict, names: list[str], probs: list[float],
                      pairs: list[tuple[str, str]]) -> dict:
    """The Jev wire answer for one question. Ties go to the option listed first."""
    kind = q["type"]
    if kind == NOUL:
        return {"type": NOUL, "noul": round(float(probs[names.index("true")]), 6)}
    best = max(range(len(probs)), key=lambda i: (probs[i], -i))
    n = len(names)
    conf = 1.0 if n == 1 else (probs[best] - 1.0 / n) / (1.0 - 1.0 / n)
    dist = {k: round(float(p), 6) for k, p in zip(names, probs)}
    if kind == CHOICE:
        return {"type": CHOICE, "choice": names[best], "confidence": round(conf, 6),
                "probabilities": dist}
    expected = sum(int(k) * float(p) for k, p in zip(names, probs))
    return {"type": SCORE, "score": round(expected, 6), "confidence": round(conf, 6),
            "level": pairs[best][0], "legend": {str(i): p[0] for i, p in enumerate(pairs)},
            "probabilities": dist}


def _ask(endpoint: str, protocol: dict, state: Any, q: dict, names: list[str],
         pairs: list[tuple[str, str]], *, post: _Post) -> tuple[list[float], dict]:
    letters = [option_label(i) for i in range(len(pairs))]
    msgs = render_messages(protocol, state, q, pairs)
    r = read_letters(endpoint, msgs, letters, post=post)
    temp = float((protocol.get("temperatures") or {}).get(q["type"], 1.0)) or 1.0
    probs = _softmax([lp / temp for lp in r["logprobs"]])
    raw = _softmax(r["logprobs"])
    coverage = sum(p for p, seen in zip(raw, r["observed"]) if seen)
    return probs, {"coverage": round(coverage, 6), "prompt_tokens": r["prompt_tokens"],
                   "cached_tokens": r["cached_tokens"], "prompt_ms": r["prompt_ms"]}


def _tournament(endpoint: str, protocol: dict, state: Any, q: dict, names: list[str],
                pairs: list[tuple[str, str]], *, post: _Post) -> tuple[list[float], dict]:
    """More options than one pass reads: blocks, the best of each go on."""
    if len(pairs) <= MAX_ONE_PASS:
        return _ask(endpoint, protocol, state, q, names, pairs, post=post)
    idx = list(range(len(pairs)))
    meta = {"passes": 0, "coverage": 1.0}
    while len(idx) > MAX_ONE_PASS:
        nxt = []
        for s in range(0, len(idx), MAX_ONE_PASS):
            block = idx[s:s + MAX_ONE_PASS]
            if len(block) == 1:
                nxt += block
                continue
            p, m = _ask(endpoint, protocol, state, q, [names[i] for i in block],
                        [pairs[i] for i in block], post=post)
            meta["passes"] += 1
            meta["coverage"] = min(meta["coverage"], m["coverage"])
            nxt += [block[i] for i in sorted(range(len(block)), key=lambda i: -p[i])[:_TOURNAMENT_KEEP]]
        idx = nxt
    p, m = _ask(endpoint, protocol, state, q, [names[i] for i in idx], [pairs[i] for i in idx],
                post=post)
    meta["passes"] += 1
    meta["coverage"] = min(meta["coverage"], m["coverage"])
    floor = 1e-4
    out = [floor] * len(pairs)
    for j, i in enumerate(idx):
        out[i] = p[j]
    z = sum(out)
    return [v / z for v in out], meta


def decide(endpoint: str, protocol_id: str, state: Any, questions: dict, *,
           post: Optional[_Post] = None) -> dict:
    """Answer every question about ``state``. Returns ``{answers, meta, elapsed_ms}``.

    A question that cannot be asked (bad shape) fails the whole request before
    any engine call — the caller sees one clear error, never half an answer.
    """
    protocol = PROTOCOLS.get(protocol_id)
    if protocol is None:
        raise DecideError(f"unknown decision protocol {protocol_id!r} "
                          f"(known: {', '.join(PROTOCOLS)})")
    if not isinstance(questions, dict) or not questions:
        raise DecideError("'questions' must be a non-empty object of {id: question}")
    plan = {key: (q, *_options(key, q, protocol)) for key, q in questions.items()}
    t0 = time.monotonic()
    answers, meta = {}, {}
    for key, (q, names, pairs) in plan.items():
        tq = time.monotonic()
        probs, m = _tournament(endpoint, protocol, state, q, names, pairs, post=post)
        answers[key] = answer_from_probs(q, names, probs, pairs)
        meta[key] = {**m, "ms": round((time.monotonic() - tq) * 1000, 1)}
    return {"answers": answers, "meta": meta,
            "elapsed_ms": round((time.monotonic() - t0) * 1000, 1)}


# ---------------------------------------------------------------------------
# Bundles
# ---------------------------------------------------------------------------

def decision_block(bundle) -> Optional[dict]:
    """``bundle.prompting["decision"]`` — the protocol a decide bundle is asked in."""
    block = ((getattr(bundle, "prompting", None) or {}).get("decision"))
    return block if isinstance(block, dict) and block.get("protocol") in PROTOCOLS else None


def protocol_for_source(repo: Optional[str]) -> Optional[str]:
    """The protocol of a known upstream repo, or None."""
    if not repo:
        return None
    repo = repo.split(":", 1)[-1].strip().lower()
    for pid, p in PROTOCOLS.items():
        if repo in (s.lower() for s in p.get("sources", [])):
            return pid
    return None


def enable_bundle(bundle_id: str, *, protocol: Optional[str] = None, root=None) -> dict:
    """Make an installed text bundle a DECISION bundle.

    Sets ``capability = "decide"`` (so no chat tier ever routes to it), records
    the protocol in ``prompting["decision"]`` and clears the qualification — a
    chat activation proves nothing about letter readout, so the bundle is
    re-activated by the decide qualifier on its first use.
    """
    from pathlib import Path

    from okuro.ai_models.bundle import bundles_root, load_bundle, write_bundle

    base = Path(root) if root is not None else bundles_root()
    bundle = load_bundle(base / bundle_id)
    if bundle is None:
        return {"ok": False, "error": f"unknown bundle: {bundle_id}"}
    if bundle.engine not in ("llama-server", "llama-cpp-python"):
        return {"ok": False, "error": f"{bundle_id}: decisions need a llama.cpp engine, "
                                      f"not {bundle.engine!r}"}
    src = (bundle.source or {})
    pid = protocol
    for key in ("repo", "catalog_id", "url", "id", "ref"):
        if pid:
            break
        val = str(src.get(key) or "")
        pid = protocol_for_source(val.split("huggingface.co/", 1)[-1])
    if pid not in PROTOCOLS:
        return {"ok": False, "error": f"{bundle_id}: no decision protocol given or known for "
                                      f"source {src.get('repo') or src!r} "
                                      f"(known: {', '.join(PROTOCOLS)})"}
    bundle.capability = "decide"
    bundle.prompting = {**(bundle.prompting or {}), "decision": {"protocol": pid}}
    bundle.context_length = min(bundle.context_length or DECIDE_CTX, DECIDE_CTX)
    # A decision is one prefill and one token: speculative decoding drafts
    # tokens that are never generated, and its draft model costs VRAM.
    bundle.engine_args = {k: v for k, v in (bundle.engine_args or {}).items()
                          if k not in ("spec-type", "draft-max", "draft-min", "reasoning-budget")}
    bundle.qualification = None
    write_bundle(bundle, root=base)
    try:
        from okuro.bridge.local_models import invalidate

        invalidate()
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "bundle_id": bundle_id, "capability": "decide", "protocol": pid}


# ---------------------------------------------------------------------------
# Activation proof
# ---------------------------------------------------------------------------

#: Questions any decision model must get right. Unambiguous on purpose: this
#: proves the protocol and the readout are wired, not how good the model is.
PROBE_CASES = [
    ({"ticket": "I was charged twice for my order and want my money back."},
     {"type": CHOICE, "instructions": "Which team should handle this ticket?",
      "criteria": {"billing": "payments, charges, refunds", "shipping": "delivery and tracking",
                   "technical": "bugs, login, errors"}}, "billing"),
    ("The parcel arrived on Tuesday, two days early, in perfect condition.",
     {"type": NOUL, "instructions": "The customer is complaining about a problem."}, False),
    ("The server is down and no customer can log in. Revenue stops every minute.",
     {"type": SCORE, "instructions": "How urgent is this?",
      "criteria": ["can wait", "this week", "today", "right now"]}, 3),
]


def decision_checks(bundle, *, post: Optional[_Post] = None) -> Callable[[object], dict]:
    """The serving checks of capability ``decide``: every probe case answered
    right with the letter readout fully observed. Replaces the chat / tool /
    reasoning checks, which say nothing about a decision model."""
    block = decision_block(bundle)

    def run(eng) -> dict:
        if block is None:
            return {"decide_ok": False, "decide_error": "bundle carries no decision protocol"}
        wrong, timings = [], []
        for state, q, expect in PROBE_CASES:
            try:
                out = decide(eng.endpoint, block["protocol"], state, {"q": q}, post=post)
            except Exception as exc:  # noqa: BLE001 — reported, never raised
                return {"decide_ok": False, "decide_error": f"{type(exc).__name__}: {exc}"}
            a, m = out["answers"]["q"], out["meta"]["q"]
            timings.append(m["ms"])
            got = (a.get("choice") if q["type"] == CHOICE else
                   a["noul"] >= 0.5 if q["type"] == NOUL else
                   max(a["probabilities"], key=a["probabilities"].get))
            if str(got) != str(expect) or m["coverage"] < 0.95:
                wrong.append({"q": q["instructions"], "got": got, "expected": expect,
                              "coverage": m["coverage"]})
        ok = not wrong
        res = {"decide_ok": ok, "decide": {"protocol": block["protocol"],
                                           "probe_ms": timings, "wrong": wrong}}
        if not ok:
            res["decide_error"] = f"{len(wrong)} of {len(PROBE_CASES)} probe decisions wrong: {wrong}"
        return res

    return run


__all__ = ["CHOICE", "NOUL", "PROTOCOLS", "QUESTION_TYPES", "SCORE", "DecideError",
           "answer_from_probs", "decide", "decision_block", "decision_checks", "enable_bundle",
           "option_label", "protocol_for_source", "read_letters", "render_messages"]
