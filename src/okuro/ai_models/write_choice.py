# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: THE Write rule — which local text engine "Local Quick", "Local Best"
#          and "Auto" mean, decided from MEASURED qualification data only
#          (speed, tool round trip, serving context, placement), never from a
#          pinned id. One rule for every consumer: the chat picker, chat's
#          Auto routing, the ability map's Write Quick/Best (Make) and the
#          bridge's local tier aliases.
# index:
#   RESERVE_TOKENS / CHARS_PER_TOKEN / BITS_PER_WEIGHT
#   def params_b          (model-card params, else estimated from file size)
#   def quality           (the stated quality proxy)
#   def full_speed / one_gpu / usable
#   def quick / best / balanced / long_ctx / ranked
#   def tokens_for        (input length -> context tokens needed)
#   def pick_auto         (Auto: text -> Write, picture -> See, else cloud)
#   def fit_input         (C3: a chosen engine too short for the input -> one that holds it)
#   def tier_picks        (bridge aliases fast / standard / quality / long-ctx; one card only)
# AGENT_HEADER_END -->
"""Which local engine Quick, Best and Auto mean — from measured data.

**Rows.** One dict per engine, the shape ``bridge.local_models`` builds from a
bundle's qualification stamp: ``id, capability, activated, tok_s, tools_ok,
serving_ctx, params_b, size_gb, quant, placement {mode, gpus, speed},
vision_ok``.

**Usable at all.** Activated (it passed its test here) AND stamped at full
GPU speed (``placement.speed == "fast"``: on one card or split across cards).
An engine stamped in a CPU-offload placement is left out until it is tested
again — its measured speed is the offload speed, and Q4 (2026-09-26) rules
that a context which drops an engine into offload is never chosen when a
smaller one keeps it on the GPU(s). With ``needs_tools`` the engine must also
have PASSED the tool round trip (``tools_ok is True``): a chat always carries
okuro's tools, so an engine without them cannot hold a chat.

**Ranked by what the user waits for** (the owner, 2026-09-28): the time until
a readable answer appears, not decode speed. Each Write engine is measured by
:mod:`okuro.inference.visible` and stamped ``qualification["visible"]``:
``cold_start_s`` (load until ready), ``ttv_s`` / ``ttv_cold_s`` (request →
first ~200 VISIBLE tokens, thinking excluded; warm / right after the load),
``visible_ok`` (a visible answer within a 1,024-token budget, as served) and
``thinking`` (none / switchable / always — with the switch or
``--reasoning-budget`` okuro applies). ``first answer = cold_start_s +
ttv_cold_s``. Once any engine is measured, an engine without ``visible_ok``
is never picked (:func:`not_answering` names it); a machine nobody measured
yet keeps the tok/s order.

**Quick** (= ``fast``) = the soonest first answer among usable one-card
engines of >= 7B (``QUICK_MIN_PARAMS_B``, D1) that answer visibly; within
10 % + 0.5 s of the soonest, the smaller footprint wins.

**Auto** (= ``standard``) = the STRONGEST (quality proxy) one-card engine of
>= 7B that answers visibly with a warm answer within ``AUTO_TTV_MAX_S`` (5 s)
and a cold start within ``AUTO_COLD_MAX_S`` (30 s) and holds the input; none
within both → the soonest first answer of the rest (:func:`ranked`).

**Aliases** (background work — the code-index scan, agent runs): one card
only. ``fast`` = Quick, ``standard`` = Auto's text pick, ``quality`` = the
strongest one-card engine that answers visibly, ``long-ctx`` = the longest.

**See** (capability ``vlm``) uses the same rules over See engines, measured
with the red test picture; ``answer_ok`` (the answer named the colour) is
part of "answers visibly".

**Best** (Local Best, the picker only) = the strongest engine that answers
visibly — one card or two, thinking allowed if bounded; tie → sooner.

**Quality proxy** (stated, not measured quality): ``params_b × passed/3``
where the three checks are chat (activation passed), a measured speed, and
the tool round trip. ``params_b`` is the model card's parameter count; when
the card has none it is ESTIMATED from the weights' size and quantisation
(``size × 8 / bits-per-weight``) and labelled so. A mixture-of-experts model
counts its total parameters.

**Auto in chat** (:func:`pick_auto`) — decided when a chat starts, from its
first message: a picture attached → local when a vision engine (See) can run
now (it looks at the picture through the ``make`` tool; the chat runs on the
text pick), else cloud · text → :func:`balanced` over the engines that run
now · none → cloud. "Runs now" is the ability map's A12 test.

**Every usable engine is on Auto's ranking** (:func:`ranked`), so each one is
chosen in some state of this computer: when every engine ranked above it
cannot run now, or cannot hold the input. An engine that is never the first
choice in practice is *dominated* — a faster AND stronger one exists — and is
named as such for the clean-up list.
"""

from __future__ import annotations

from typing import Iterable, Optional

#: Context tokens a chat turn needs beyond the user's words: okuro's tool
#: schemas + system prompt + the answer. The same floor okuro serves at
#: (placement.MIN_SERVING_CTX) — a context below it cannot hold a tool turn.
RESERVE_TOKENS = 8192
#: Quick's floor (D1, the owner 2026-09-28): the fastest engine of at least 7B
#: parameters. Without it Quick was a 0.6B model — fast, but its answers
#: were wrong ("foxes hibernate"), and the ``fast`` alias the daemon's
#: code-index scan uses followed it.
QUICK_MIN_PARAMS_B = 7.0
#: Quick: first answers within 10 % + 0.5 s of the soonest are a tie, and the
#: smaller footprint wins it (cold starts vary a few seconds with the page cache).
QUICK_TIE = 0.10
QUICK_TIE_S = 0.5
#: Auto / ``standard`` (stated thresholds, 2026-09-28): an engine qualifies for
#: "strongest that still feels immediate" when its warm answer (~200 visible
#: tokens, a readable paragraph) arrives within 5 s and its cold start — what
#: the first message of a new chat pays — within 30 s.
AUTO_TTV_MAX_S = 5.0
AUTO_COLD_MAX_S = 30.0
#: Characters per token for a first estimate of an input's size (the local
#: agent loop's starting figure, bridge/local_agent.py).
CHARS_PER_TOKEN = 3.2

#: Bits per weight of common GGUF quantisations (llama.cpp's own figures),
#: for estimating parameters from file size when a model card names none.
BITS_PER_WEIGHT = {
    "Q2_K": 2.63, "Q3_K_S": 3.5, "Q3_K_M": 3.91, "Q3_K_L": 4.27,
    "Q4_0": 4.55, "Q4_K_S": 4.58, "Q4_K_M": 4.85, "Q4_K_XL": 4.9,
    "Q5_0": 5.54, "Q5_K_S": 5.54, "Q5_K_M": 5.69, "Q6_K": 6.56,
    "Q8_0": 8.5, "F16": 16.0, "BF16": 16.0, "F32": 32.0,
}
_GIB = 1024 ** 3


def _num(v) -> Optional[float]:
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def params_b(row: dict) -> tuple[Optional[float], Optional[str]]:
    """``(billions, basis)`` — ``"card"`` from the model card, ``"size"``
    estimated from the weights, ``(None, None)`` when neither is known."""
    p = _num(row.get("params_b"))
    if p:
        return p, "card"
    size = _num(row.get("size_gb"))
    quant = str(row.get("quant") or "").upper().replace("-", "_")
    bpw = BITS_PER_WEIGHT.get(quant)
    if size and bpw:
        return round(size * _GIB * 8 / bpw / 1e9, 1), "size"
    return None, None


def checks_passed(row: dict) -> int:
    """Chat (activation passed) + a measured speed + the tool round trip."""
    return (int(row.get("activated") is True) + int(bool(_num(row.get("tok_s"))))
            + int(row.get("tools_ok") is True))


def quality(row: dict) -> float:
    """The stated quality proxy: ``params_b × passed checks / 3``."""
    p, _ = params_b(row)
    return round((p or 0.0) * checks_passed(row) / 3.0, 2)


def _placement(row: dict) -> dict:
    return row.get("placement") or {}


def full_speed(row: dict) -> bool:
    """Stamped at GPU speed. A stamp without a placement predates placement
    stamps; those engines were single-card by construction."""
    pl = _placement(row)
    return (pl.get("speed") or "fast") == "fast"


def one_gpu(row: dict) -> bool:
    gpus = _placement(row).get("gpus")
    return full_speed(row) and (not gpus or len(gpus) == 1)


def usable(row: dict, *, needs_tools: bool = True, capability: str = "llm") -> bool:
    if row.get("activated") is not True or row.get("capability") != capability:
        return False
    if not full_speed(row):
        return False
    if needs_tools and row.get("tools_ok") is not True:
        return False
    if capability == "vlm" and row.get("vision_ok") is False:
        return False
    return True


def _pool(rows: Iterable[dict], *, needs_tools: bool, capability: str,
          runnable: Optional[set] = None) -> list[dict]:
    out = [r for r in rows if usable(r, needs_tools=needs_tools, capability=capability)]
    if runnable is not None:
        out = [r for r in out if r["id"] in runnable]
    return out


def _tok(r: dict) -> float:
    return _num(r.get("tok_s")) or 0.0


def _ctx(r: dict) -> int:
    return int(_num(r.get("serving_ctx")) or 0)


# --- time to visible answer (inference.visible stamps) -------------------------

def _vis(r: dict) -> dict:
    return r.get("visible") or {}


def measured(r: dict) -> bool:
    """Has this engine been through the time-to-visible-answer probe?"""
    v = _vis(r)
    return v.get("cold_start_s") is not None and "visible_ok" in v


def answers_visibly(r: dict) -> bool:
    """A visible answer within the budget — and, for See, a CORRECT one (the
    test picture's colour): a fast wrong answer is never picked. An answer
    that showed the engine's own self-talk ("Wait, I need to …",
    ``visible.self_talk``) is not an answer either."""
    v = _vis(r)
    return (v.get("visible_ok") is True and v.get("ttv_s") is not None
            and v.get("answer_ok") is not False and not v.get("self_talk"))


def first_answer_s(r: dict) -> float:
    """What the first message of a chat costs from cold: load + time until the
    first ~200 visible tokens. Unmeasured → infinity."""
    v = _vis(r)
    if not answers_visibly(r):
        return float("inf")
    return float(v.get("cold_start_s") or 0.0) + float(v.get("ttv_cold_s") or v["ttv_s"])


def warm_ttv_s(r: dict) -> float:
    return float(_vis(r).get("ttv_s")) if answers_visibly(r) else float("inf")


def _footprint(r: dict) -> float:
    return _num(r.get("vram_gb")) or _num(r.get("size_gb")) or 0.0


def _answering(pool: list[dict]) -> tuple[list[dict], bool]:
    """``(candidates, by_time)``. Once ANY engine of the pool was measured,
    only measured engines that answered visibly count and time decides; a
    pool nobody measured yet (a fresh machine) keeps the tok/s order."""
    if any(measured(r) for r in pool):
        return [r for r in pool if measured(r) and answers_visibly(r)], True
    return pool, False


def _floored(pool: list[dict]) -> list[dict]:
    floor = [r for r in pool if (params_b(r)[0] or 0.0) >= QUICK_MIN_PARAMS_B]
    return floor or pool


def _within_auto(r: dict) -> bool:
    return (warm_ttv_s(r) <= AUTO_TTV_MAX_S
            and float(_vis(r).get("cold_start_s") or 0.0) <= AUTO_COLD_MAX_S)


def quick(rows: Iterable[dict], *, needs_tools: bool = True, capability: str = "llm",
          runnable: Optional[set] = None,
          bias: Optional[dict] = None) -> Optional[str]:
    """The engine whose FIRST ANSWER comes soonest from cold (cold start + time
    to visible answer), among usable one-card engines of >= 7B that answered
    visibly. Within ``QUICK_TIE`` of the soonest, the smaller footprint wins.
    Unmeasured machine: the fastest tok/s (smaller on a tie)."""
    pool = _floored([r for r in _pool(rows, needs_tools=needs_tools, capability=capability,
                                      runnable=runnable) if one_gpu(r)])
    pool, by_time = _answering(pool)
    if not pool:
        return None
    if not by_time:
        return sorted(pool, key=lambda r: (-_tok(r), params_b(r)[0] or 0.0,
                                           r["id"]))[0]["id"]
    # ``bias`` (engine id -> multiplier within [0.85, 1.15], better.thumbs_factor)
    # is the user's thumbs on MEASURED time; it only reorders this admitted pool.
    bias = bias or {}

    def t(r: dict) -> float:
        return first_answer_s(r) * float(bias.get(r["id"], 1.0))

    soonest = min(t(r) for r in pool)
    tied = [r for r in pool if t(r) <= soonest * (1 + QUICK_TIE) + QUICK_TIE_S]
    return sorted(tied, key=lambda r: (float(bias.get(r["id"], 1.0)), _footprint(r), t(r),
                                       r["id"]))[0]["id"]


def best(rows: Iterable[dict], *, needs_tools: bool = True, capability: str = "llm",
         runnable: Optional[set] = None) -> Optional[str]:
    """Strongest engine (quality proxy) that answers visibly — one card or two,
    thinking allowed; tie → sooner first answer (or faster), then id."""
    pool, by_time = _answering(_pool(rows, needs_tools=needs_tools, capability=capability,
                                     runnable=runnable))
    if not pool:
        return None
    key = (lambda r: (-quality(r), first_answer_s(r), r["id"])) if by_time else \
        (lambda r: (-quality(r), -_tok(r), r["id"]))
    return sorted(pool, key=key)[0]["id"]


def ranked(rows: Iterable[dict], *, needs_tools: bool = True, capability: str = "llm",
           runnable: Optional[set] = None) -> list[dict]:
    """Auto's order; every engine that answers visibly is on it.

    Measured: (1) one card, >= 7B, warm answer <= AUTO_TTV_MAX_S and cold start
    <= AUTO_COLD_MAX_S — strongest first · (2) the other one-card >= 7B —
    soonest first answer first · (3) one card under 7B — soonest first ·
    (4) two cards — strongest first. Unmeasured machine: one card strongest
    first, then two cards.
    """
    pool = _pool(rows, needs_tools=needs_tools, capability=capability, runnable=runnable)
    cands, by_time = _answering(pool)
    if not by_time:
        return sorted(cands, key=lambda r: (0 if one_gpu(r) else 1, -quality(r), -_tok(r),
                                            r["id"]))

    def tier(r: dict) -> int:
        if not one_gpu(r):
            return 4
        if (params_b(r)[0] or 0.0) < QUICK_MIN_PARAMS_B:
            return 3
        return 1 if _within_auto(r) else 2

    def key(r: dict):
        t = tier(r)
        if t in (1, 4):
            return (t, -quality(r), first_answer_s(r), r["id"])
        return (t, first_answer_s(r), -quality(r), r["id"])

    return sorted(cands, key=key)


def balanced(rows: Iterable[dict], *, needs_tools: bool = True, capability: str = "llm",
             runnable: Optional[set] = None, need_tokens: int = 0) -> Optional[str]:
    """Auto's text pick: the first engine on :func:`ranked` that holds ``need_tokens``."""
    for r in ranked(rows, needs_tools=needs_tools, capability=capability, runnable=runnable):
        if _ctx(r) >= need_tokens:
            return r["id"]
    return None


def long_ctx(rows: Iterable[dict], *, needs_tools: bool = True, capability: str = "llm",
             runnable: Optional[set] = None) -> Optional[str]:
    """The engine (answering visibly) that holds the longest input; tie → one
    card, stronger, sooner."""
    pool, by_time = _answering(_pool(rows, needs_tools=needs_tools, capability=capability,
                                     runnable=runnable))
    if not pool:
        return None
    return sorted(pool, key=lambda r: (-_ctx(r), 0 if one_gpu(r) else 1, -quality(r),
                                       first_answer_s(r) if by_time else -_tok(r),
                                       r["id"]))[0]["id"]


def dominated(rows: Iterable[dict], *, needs_tools: bool = True,
              capability: str = "llm") -> list[str]:
    """Engines another beats on time AND strength AND context (at least as good
    on all three, better on one): never Auto's first choice while that engine
    can run — the clean-up list's first candidates. Time = first answer from
    cold when measured, else tok/s."""
    pool, by_time = _answering(_pool(rows, needs_tools=needs_tools, capability=capability))

    def fast(r: dict) -> float:
        return -first_answer_s(r) if by_time else _tok(r)

    out = []
    for r in pool:
        for o in pool:
            # a two-card engine never dominates a one-card one: it costs both cards
            if o is r or (one_gpu(r) and not one_gpu(o)):
                continue
            ge = (fast(o) >= fast(r) and quality(o) >= quality(r) and _ctx(o) >= _ctx(r))
            gt = (fast(o) > fast(r) or quality(o) > quality(r) or _ctx(o) > _ctx(r))
            if ge and gt:
                out.append(r["id"])
                break
    return sorted(out)


def not_answering(rows: Iterable[dict], *, capability: str = "llm") -> list[str]:
    """Measured engines that gave NO visible answer within the budget (a
    thinker nothing could bound): never picked; named for the clean-up list."""
    return sorted(r["id"] for r in rows if r.get("capability") == capability
                  and r.get("activated") is True and measured(r) and not answers_visibly(r))


def tokens_for(text: str = "", *, extra_chars: int = 0) -> int:
    """Context tokens a first turn needs: its words (estimated) + the reserve."""
    chars = len(text or "") + int(extra_chars or 0)
    return int(chars / CHARS_PER_TOKEN) + RESERVE_TOKENS


def pick_auto(rows: Iterable[dict], *, text: str = "", has_image: bool = False,
              runnable: Optional[set] = None, extra_chars: int = 0) -> dict:
    """Auto's decision for a new chat. ``{"where": "local"|"cloud", "engine",
    "ability", "reason"}`` — ``reason`` is a short user-facing sentence."""
    rows = list(rows)
    need = tokens_for(text, extra_chars=extra_chars)
    if has_image:
        # The picture is looked at by See (the ``make`` tool, ability "see",
        # on this computer's vision engine); the chat itself runs on Write's
        # pick, or on the vision engine when no Write engine can run now
        # (vision engines passed the tool round trip too).
        see = balanced(rows, capability="vlm", runnable=runnable, need_tokens=need)
        if see:
            eid = balanced(rows, runnable=runnable, need_tokens=need) or see
            return {"where": "local", "engine": eid, "see_engine": see, "ability": "see",
                    "need_tokens": need,
                    "reason": "A picture is attached: See looks at it on this computer."}
        return {"where": "cloud", "engine": None, "ability": "see", "need_tokens": need,
                "reason": "A picture is attached and nothing on this computer can look "
                          "at it now: your cloud assistant answers."}
    eid = balanced(rows, runnable=runnable, need_tokens=need)
    if eid:
        return {"where": "local", "engine": eid, "ability": "write", "need_tokens": need,
                "reason": "Answered on this computer."}
    longest = long_ctx(rows, runnable=runnable)
    too_long = longest is not None and need > _ctx(next(r for r in rows if r["id"] == longest))
    return {"where": "cloud", "engine": None, "ability": "write", "need_tokens": need,
            "reason": ("Too long for this computer's engines: your cloud assistant answers."
                       if too_long else
                       "Nothing on this computer can answer right now: your cloud "
                       "assistant answers.")}


def fit_input(engine_id: Optional[str], rows: Iterable[dict], *, text: str = "",
              runnable: Optional[set] = None, extra_chars: int = 0,
              capability: str = "llm") -> tuple[Optional[str], bool]:
    """C3 — ``(engine, switched)``. The chosen engine if it holds the input;
    else the SOONEST-answering usable engine that does (one card first); else the
    original (the gateway then answers with its own limit)."""
    rows = list(rows)
    need = tokens_for(text, extra_chars=extra_chars)
    by_id = {r["id"]: r for r in rows}
    if engine_id is None or _ctx(by_id.get(engine_id, {})) >= need:
        return engine_id, False
    pool, by_time = _answering(_pool(rows, needs_tools=True, capability=capability,
                                     runnable=runnable))
    pool = [r for r in pool if _ctx(r) >= need]
    if not pool:
        return engine_id, False
    pick = sorted(pool, key=lambda r: (0 if one_gpu(r) else 1,
                                       first_answer_s(r) if by_time else -_tok(r),
                                       -quality(r), r["id"]))[0]["id"]
    return pick, pick != engine_id


def tier_picks(rows: Iterable[dict]) -> dict:
    """The bridge's local aliases on this rule (no runnable-now filter: the
    gateway waits its turn in the GPU queue).

    ``fast`` = Quick · ``standard`` = Auto's text pick · ``quality`` = the
    strongest · ``long-ctx`` = the longest context — ALL among engines that
    fit ONE graphics card (coordinator rule, 2026-09-28). These aliases are
    what background work calls (the daemon's code-index scan, local agent
    runs); a two-card engine would take both cards from everything else, so
    it is reached only when a user picks Local Best in the chat picker.
    Tool-passed engines first; when none passed the tool round trip, every
    usable text engine (a bare completion needs no tools).
    """
    rows = [r for r in rows if r.get("capability") == "llm" and one_gpu(r)]
    for needs_tools in (True, False):
        q = quick(rows, needs_tools=needs_tools)
        b = best(rows, needs_tools=needs_tools)
        if q or b:
            out = {"fast": q or b, "standard": balanced(rows, needs_tools=needs_tools) or b,
                   "quality": b or q,
                   "long-ctx": long_ctx(rows, needs_tools=needs_tools) or b}
            return {k: v for k, v in out.items() if v}
    return {}


def describe(row: dict) -> dict:
    """The numbers behind a pick, for the folded Details and the evidence."""
    p, basis = params_b(row)
    return {"engine": row.get("id"), "name": row.get("display_name") or row.get("id"),
            "tok_s": _num(row.get("tok_s")), "serving_ctx": _ctx(row) or None,
            "params_b": p, "params_basis": basis, "quality": quality(row),
            "gpus": list(_placement(row).get("gpus") or
                         ([row["gpu"]] if row.get("gpu") is not None else [])),
            "one_gpu": one_gpu(row), "tools_ok": row.get("tools_ok"),
            "cold_start_s": _vis(row).get("cold_start_s"), "ttv_s": _vis(row).get("ttv_s"),
            "ttv_cold_s": _vis(row).get("ttv_cold_s"),
            "visible_ok": _vis(row).get("visible_ok"), "thinking": _vis(row).get("thinking"),
            "first_answer_s": (round(first_answer_s(row), 2)
                               if answers_visibly(row) else None)}


__all__ = ["AUTO_COLD_MAX_S", "AUTO_TTV_MAX_S", "BITS_PER_WEIGHT", "CHARS_PER_TOKEN",
           "QUICK_MIN_PARAMS_B", "RESERVE_TOKENS", "answers_visibly", "balanced", "best",
           "checks_passed", "describe", "dominated", "first_answer_s", "fit_input",
           "full_speed", "long_ctx", "measured", "not_answering", "one_gpu", "params_b",
           "pick_auto", "quality", "quick", "ranked", "tier_picks", "tokens_for", "usable",
           "warm_ttv_s"]
