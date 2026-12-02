# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The BLIND ARENA (owner 2026-11-04, paraphrased: judge the models, in normal and in
#          inside an isolation): two results of the SAME words from two DIFFERENT models,
#          side by side, names hidden and the sides shuffled; the owner picks the
#          better one (or a tie, or both bad) and may tap the criteria that
#          decided it; the names show only after the pick. Pairs come from every
#          place the same words met several models — a compare ("Try other
#          models", a make with several models), a list run x models, the same
#          words made again on another model — all one rule here: same Module,
#          same Made kind, the same words (make.user_words_of, normalised),
#          different models (make.model_of). One vote per pair (arena_votes,
#          migration 243); a second vote on it replaces the first.
#          The RANKING per Made kind (and per criterion where tapped) is a
#          Bradley-Terry fit, not Elo: the same votes give the same ranking in
#          any order, and a weak prior keeps a model with three votes from the
#          top. Everything is read and written in the running scope's store
#          (assets store.get_db: inside an isolation its own only).
# index:
#   OUTCOMES / RULE / NOT_ENOUGH / SOURCES
#   def pool                 (every pairable result of a kind, grouped by words)
#   def next_pair            (the pair to show: the least-voted model pair first)
#   def vote / undo          (one vote per pair; the reveal: both models' names)
#   def bradley_terry        (strengths from wins / ties, MM with a prior)
#   def ranking / rankings   (per kind; per criterion where tapped)
#   def counts               (what the arena page says before a pair)
# AGENT_HEADER_END -->
"""The blind arena: same words, two models, names hidden — and the ranking it builds."""

from __future__ import annotations

import json
import logging
import math
import random
from collections import defaultdict
from typing import Any, Callable, Iterable, Optional

log = logging.getLogger("okuro.ai_models.arena")

OUTCOMES = ("left", "right", "tie", "both_bad")
#: The ranking's rule, as data the page reads with every answer.
#:   min_votes — a model needs this many votes in a kind before it gets a rank
#:   prior — virtual even games against an average model (keeps few votes humble)
#:   scale — rating = base + scale * log10(strength); base = an average model
RULE = {"min_votes": 5, "prior": 2.0, "scale": 400, "base": 1000}
NOT_ENOUGH = "not enough judged yet ({n})"
#: Where a pair came from (the same words met several models in …)
SOURCES = ("compare", "list", "words")
_SOURCE_ORDER = {s: i for i, s in enumerate(SOURCES)}

#: Test seam: a random source for the pair choice and the sides.
RNG: Optional[Callable[[], random.Random]] = None


def _rng() -> random.Random:
    return RNG() if RNG is not None else random.SystemRandom()


def _db(db=None):
    if db is not None:
        return db
    from okuro.assets import store

    return store.get_db()


def _loads(text: Any, default):
    try:
        got = json.loads(text) if isinstance(text, str) else text
    except (TypeError, ValueError):
        return default
    return got if got is not None else default


def _norm(words: Optional[str]) -> str:
    return " ".join(str(words or "").lower().split())


def _groups_of(meta: dict) -> set[str]:
    """Every compare group this result is in (its own make's, the ones it
    joined, an early compare's id in its settings)."""
    run = meta.get("run") or {}
    out = set()
    own = run.get("compare")
    if isinstance(own, dict) and own.get("group"):
        out.add(str(own["group"]))
    for c in meta.get("compare_in") or []:
        if isinstance(c, dict) and c.get("group"):
            out.add(str(c["group"]))
    legacy = ((meta.get("recipe") or {}).get("settings") or {}).get("compare")
    if isinstance(legacy, str) and legacy:
        out.add(legacy)
    return out


def _set_run(meta: dict) -> Optional[str]:
    row = (meta.get("run") or {}).get("set")
    if isinstance(row, dict) and row.get("run") is not None:
        return str(row["run"])
    return None


def _entry(row: dict, meta: dict) -> Optional[dict]:
    """One result as the arena keeps it: id, kind, model, module, words key,
    its compare groups and list run — or None (no model, no words)."""
    from okuro.ai_models.judge_sheet import tags_of
    from okuro.media.made import _kind_of
    from okuro.media.make import model_of, user_words_of

    model = model_of({"meta": meta})
    if not model:
        return None
    words = user_words_of({"meta": meta})
    if not words or not words.strip():
        return None
    kind = _kind_of({"kind": row["kind"], "meta": meta, "tags": tags_of(row)})
    module = (meta.get("recipe") or {}).get("ability") or meta.get("module")
    return {"id": row["id"], "kind": kind, "model": model, "module": module,
            "words": words.strip(), "key": (module, kind, _norm(words)),
            "groups": _groups_of(meta), "set_run": _set_run(meta),
            "mime": row.get("mime"), "store_kind": row["kind"], "meta": meta}


def _source(a: dict, b: dict) -> str:
    if a["groups"] & b["groups"]:
        return "compare"
    if a["set_run"] and a["set_run"] == b["set_run"]:
        return "list"
    return "words"


def pool(kind: Optional[str] = None, *, db: Any = None) -> dict[tuple, dict[str, list[dict]]]:
    """``{(module, kind, words): {model: [results]}}`` — only words that met two
    or more models. Made's own filters (no test render, no input, no other
    tool's results); ``kind`` None = every kind."""
    from okuro.ai_models.judge_sheet import TAGS_SQL
    from okuro.media.made import _NOT_TEST, _OKURO

    d = _db(db)
    rows = d.fetchall(
        f"SELECT a.id, a.kind, a.mime, a.meta, {TAGS_SQL} FROM assets a "
        f"WHERE {_OKURO} AND {_NOT_TEST}")
    by: dict[tuple, dict[str, list[dict]]] = defaultdict(lambda: defaultdict(list))
    for r in rows:
        e = _entry(r, _loads(r["meta"], {}))
        if e is None or (kind and e["kind"] != kind):
            continue
        by[e["key"]][e["model"]].append(e)
    return {k: dict(v) for k, v in by.items() if len(v) >= 2}


def _pair_key(a: str, b: str) -> str:
    lo, hi = sorted((str(a), str(b)))
    return f"{lo}|{hi}"


def _votes(d, kind: Optional[str] = None) -> list[dict]:
    """Every vote whose two results are still in the store, each side's model
    and its name read from the result (``make.model_named``, the one reader)."""
    from okuro.media.make import engine_name, model_named

    where, args = ("WHERE v.kind = ?", (kind,)) if kind else ("", ())
    try:
        rows = d.fetchall(
            "SELECT v.id, v.pair, v.kind, v.left_id, v.right_id, v.outcome, v.criteria, "
            "v.source, v.created_at, l.meta AS lmeta, r.meta AS rmeta FROM arena_votes v "
            "JOIN assets l ON l.id = v.left_id JOIN assets r ON r.id = v.right_id "
            f"{where} ORDER BY v.id", args)
    except Exception as exc:  # noqa: BLE001 — no table yet: no votes
        log.debug("arena votes unreadable: %s", exc)
        return []
    memo: dict[str, Optional[str]] = {}

    def name(m: str) -> Optional[str]:
        if m not in memo:
            try:
                memo[m] = engine_name(m)
            except Exception:  # noqa: BLE001 — a name never breaks the ranking
                memo[m] = None
        return memo[m]

    out = []
    for r in rows:
        ln = model_named({"meta": _loads(r["lmeta"], {})}, name=name)
        rn = model_named({"meta": _loads(r["rmeta"], {})}, name=name)
        if not ln["id"] or not rn["id"] or ln["id"] == rn["id"]:
            continue
        out.append({"id": r["id"], "pair": r["pair"], "kind": r["kind"],
                    "left": r["left_id"], "right": r["right_id"], "left_model": ln["id"],
                    "right_model": rn["id"],
                    "names": {ln["id"]: ln["name"], rn["id"]: rn["name"]},
                    "outcome": r["outcome"],
                    "criteria": [c for c in _loads(r["criteria"], []) if isinstance(c, str)],
                    "source": r["source"], "at": r["created_at"]})
    return out


def _media(e: dict) -> dict:
    """What the page needs to SHOW one side — and nothing that names its model
    (no title, no pick, no recipe)."""
    from okuro.media.made import _duration

    return {"id": e["id"], "kind": e["kind"], "mime": e["mime"],
            "url": f"/api/assets/media/{e['id']}/file",
            "duration_s": _duration({"kind": e["store_kind"], "meta": e["meta"]})}


def next_pair(kind: str, *, db: Any = None, skip: Iterable[str] = ()) -> Optional[dict]:
    """The next pair to judge in ``kind``: from the model pair with the
    FEWEST votes so far (every model pair gets seen), a pair of results not
    voted yet — a compare's first, then a list run's, then any same words —
    the sides shuffled. ``skip``: pair keys the page already passed over.
    None when every pair is voted. ``{pair, kind, words, source, left,
    right, left_to_judge}``: left / right are :func:`_media` — no model name."""
    d = _db(db)
    groups = pool(kind, db=d)
    votes = _votes(d, kind)
    voted = {v["pair"] for v in votes} | set(skip or ())
    per_models: dict[frozenset, int] = defaultdict(int)
    for v in votes:
        per_models[frozenset((v["left_model"], v["right_model"]))] += 1
    # every unvoted pair, by model pair
    open_pairs: dict[frozenset, list[tuple]] = defaultdict(list)
    for by_model in groups.values():
        models = sorted(by_model)
        for i, ma in enumerate(models):
            for mb in models[i + 1:]:
                for a in by_model[ma]:
                    for b in by_model[mb]:
                        if _pair_key(a["id"], b["id"]) not in voted:
                            open_pairs[frozenset((ma, mb))].append((a, b))
    if not open_pairs:
        return None
    rng = _rng()
    fewest = min(per_models.get(mp, 0) for mp in open_pairs)
    choices = [mp for mp in open_pairs if per_models.get(mp, 0) == fewest]
    mp = sorted(choices, key=lambda m: sorted(m))[rng.randrange(len(choices))]
    cands = open_pairs[mp]
    best = min(_SOURCE_ORDER[_source(a, b)] for a, b in cands)
    cands = [(a, b) for a, b in cands if _SOURCE_ORDER[_source(a, b)] == best]
    a, b = cands[rng.randrange(len(cands))]
    if rng.random() < 0.5:
        a, b = b, a
    return {"pair": _pair_key(a["id"], b["id"]), "kind": kind, "words": a["words"],
            "source": _source(a, b), "left": _media(a), "right": _media(b),
            "left_to_judge": sum(len(v) for v in open_pairs.values())}


class ArenaRefused(ValueError):
    """A vote the arena cannot take (not a pair of the same words, an unknown
    outcome or criterion)."""


def vote(left: str, right: str, outcome: str, criteria: Optional[list] = None, *,
         db: Any = None) -> dict:
    """The owner's pick on one pair, as shown (``left`` / ``right`` ids):
    ``left`` | ``right`` better, ``tie``, ``both_bad``; ``criteria`` = the
    criterion ids he tapped (judge_criteria.json, the kind's). Refused
    (:class:`ArenaRefused`) unless both are results of the running store,
    of the same Module, Made kind and words, by two different models. One
    vote per pair: voting it again replaces the vote. Returns ``{id, pair,
    outcome, criteria, reveal: {left: {id, name, cloud}, right: …}}`` — the
    names the page shows only now."""
    from okuro.ai_models.judge_sheet import criteria_for
    from okuro.assets import store
    from okuro.media.make import model_named

    if outcome not in OUTCOMES:
        raise ArenaRefused(f"a pick is one of {', '.join(OUTCOMES)}, not {outcome!r}")
    d = _db(db)
    rows = {}
    for side, aid in (("left", left), ("right", right)):
        a = store.get_asset(str(aid or ""), db=d)
        if not a:
            raise KeyError(aid)
        rows[side] = (_entry({"id": a["id"], "kind": a["kind"], "mime": a.get("mime"),
                              "tags": a.get("tags") or []}, a.get("meta") or {}), a)
    (le, la), (re_, ra) = rows["left"], rows["right"]
    if le is None or re_ is None:
        raise ArenaRefused("both sides need a model and words on record")
    if le["id"] == re_["id"] or le["model"] == re_["model"]:
        raise ArenaRefused("a pair is two results of two different models")
    if le["key"] != re_["key"]:
        raise ArenaRefused("a pair is the same words in the same Module and kind")
    allowed = {c["id"] for c in criteria_for(le["kind"])}
    taps = []
    for c in criteria or []:
        c = str(c)
        if c not in allowed:
            raise ArenaRefused(f"{c!r} is not a criterion of a {le['kind']}")
        if c not in taps:
            taps.append(c)
    pair = _pair_key(le["id"], re_["id"])
    with d.transaction():
        d.execute(
            "INSERT INTO arena_votes (pair, kind, left_id, right_id, outcome, criteria, source) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(pair) DO UPDATE SET "
            "left_id = excluded.left_id, right_id = excluded.right_id, "
            "outcome = excluded.outcome, criteria = excluded.criteria, "
            "source = excluded.source, "
            "created_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')",
            (pair, le["kind"], le["id"], re_["id"], outcome, json.dumps(taps), _source(le, re_)))
    row = d.fetchone("SELECT id FROM arena_votes WHERE pair = ?", (pair,))
    return {"id": row["id"] if row else None, "pair": pair, "outcome": outcome,
            "criteria": taps, "reveal": {"left": model_named(la), "right": model_named(ra)}}


def undo(vote_id: int, *, db: Any = None) -> bool:
    """Take one vote back (a mis-tap). True when there was one."""
    d = _db(db)
    with d.transaction():
        cur = d.execute("DELETE FROM arena_votes WHERE id = ?", (int(vote_id),))
    return bool(getattr(cur, "rowcount", 0))


# --- the ranking ---------------------------------------------------------------------

def bradley_terry(games: list[tuple[str, str, float]], *, prior: float = RULE["prior"],
                  iterations: int = 500, tol: float = 1e-10) -> dict[str, float]:
    """Strengths ``{model: p}`` from ``games`` ``(a, b, score_of_a)`` — 1 a won,
    0 b won, 0.5 even — the Bradley-Terry maximum-likelihood fit by Hunter's
    MM steps, ties as half a win each. ``prior``: every model also played
    that many even games against a fixed average model (strength 1), so a
    model that never lost is not infinitely strong and few votes stay near
    average. Order-free: the same games in any order give the same answer."""
    models = sorted({m for a, b, _ in games for m in (a, b)})
    if not models:
        return {}
    wins: dict[str, float] = {m: prior / 2.0 for m in models}
    n: dict[tuple, float] = defaultdict(float)
    for a, b, s in games:
        wins[a] += s
        wins[b] += 1.0 - s
        n[(a, b)] += 1.0
        n[(b, a)] += 1.0
    p = {m: 1.0 for m in models}
    for _ in range(iterations):
        nxt = {}
        for i in models:
            denom = prior / (p[i] + 1.0)
            for j in models:
                if j != i and n.get((i, j)):
                    denom += n[(i, j)] / (p[i] + p[j])
            nxt[i] = wins[i] / denom if denom > 0 else p[i]
        change = max(abs(math.log(nxt[m] / p[m])) for m in models)
        p = nxt
        if change < tol:
            break
    return p


def _games(votes: list[dict], criterion: Optional[str] = None) -> list[tuple[str, str, float]]:
    """A vote as a game (left model, right model, left's score); for a
    criterion only the votes that tapped it."""
    score = {"left": 1.0, "right": 0.0, "tie": 0.5, "both_bad": 0.5}
    return [(v["left_model"], v["right_model"], score[v["outcome"]]) for v in votes
            if criterion is None or criterion in v["criteria"]]


def _table(votes: list[dict], criterion: Optional[str]) -> dict:
    games = _games(votes, criterion)
    names = {m: n for v in votes for m, n in v["names"].items()}
    strength = bradley_terry(games)
    tally: dict[str, dict] = {}
    for v in votes:
        if criterion is not None and criterion not in v["criteria"]:
            continue
        for side, other in (("left", "right"), ("right", "left")):
            m = v[f"{side}_model"]
            t = tally.setdefault(m, {"votes": 0, "won": 0, "lost": 0, "even": 0, "both_bad": 0})
            t["votes"] += 1
            if v["outcome"] == side:
                t["won"] += 1
            elif v["outcome"] == other:
                t["lost"] += 1
            elif v["outcome"] == "tie":
                t["even"] += 1
            else:
                t["both_bad"] += 1
    rows = []
    for m, t in tally.items():
        rating = RULE["base"] + RULE["scale"] * math.log10(strength.get(m, 1.0))
        enough = t["votes"] >= RULE["min_votes"]
        rows.append({"model": m, "name": names.get(m) or m, "rating": round(rating), **t,
                     "enough": enough,
                     "says": None if enough else NOT_ENOUGH.format(n=t["votes"])})
    rows.sort(key=lambda r: (not r["enough"], -r["rating"], r["name"].lower()))
    ranked = [r for r in rows if r["enough"]]
    for i, r in enumerate(rows):
        r["rank"] = i + 1 if r["enough"] else None
        r["of"] = len(ranked)
    return {"criterion": criterion, "votes": len(games), "models": rows}


def ranking(kind: str, *, db: Any = None) -> dict:
    """``{kind, rule, votes, models: [{model, name, rating, rank, of, votes,
    won, lost, even, both_bad, enough, says}], criteria: [{criterion, name,
    votes, models}]}`` — the whole kind, then each criterion the owner
    tapped in at least one vote. A model under ``RULE["min_votes"]`` votes
    gets no rank: :data:`NOT_ENOUGH`."""
    from okuro.ai_models.judge_sheet import criteria_for

    d = _db(db)
    votes = _votes(d, kind)
    whole = _table(votes, None)
    cnames = {c["id"]: c["name"] for c in criteria_for(kind)}
    tapped = sorted({c for v in votes for c in v["criteria"]},
                    key=lambda c: (list(cnames).index(c) if c in cnames else len(cnames), c))
    crit = [{**_table(votes, c), "name": cnames.get(c, c)} for c in tapped]
    return {"kind": kind, "rule": dict(RULE), "votes": whole["votes"],
            "models": whole["models"], "criteria": crit}


def rankings(*, db: Any = None) -> dict[str, dict]:
    """``{kind: ranking(kind)}`` for every kind with a vote."""
    d = _db(db)
    try:
        kinds = [r["kind"] for r in d.fetchall("SELECT DISTINCT kind FROM arena_votes ORDER BY kind")]
    except Exception as exc:  # noqa: BLE001
        log.debug("arena kinds unreadable: %s", exc)
        return {}
    return {k: ranking(k, db=d) for k in kinds}


def counts(*, db: Any = None) -> dict:
    """``{kinds: [{kind, pairs, models, voted}]}`` — per Made kind how many
    pairs wait to be judged, between how many models, how many are voted."""
    d = _db(db)
    groups = pool(None, db=d)
    votes = _votes(d)
    voted = {v["pair"] for v in votes}
    per: dict[str, dict] = {}
    for (module, kind, _w), by_model in groups.items():
        c = per.setdefault(kind, {"kind": kind, "pairs": 0, "models": set(), "voted": 0})
        models = sorted(by_model)
        for i, ma in enumerate(models):
            for mb in models[i + 1:]:
                for a in by_model[ma]:
                    for b in by_model[mb]:
                        if _pair_key(a["id"], b["id"]) not in voted:
                            c["pairs"] += 1
                c["models"].update((ma, mb))
    for v in votes:
        per.setdefault(v["kind"], {"kind": v["kind"], "pairs": 0, "models": set(), "voted": 0})
        per[v["kind"]]["voted"] += 1
    return {"kinds": [{**c, "models": len(c["models"])} for c in
                      sorted(per.values(), key=lambda c: (-c["pairs"], c["kind"]))]}


__all__ = ["ArenaRefused", "NOT_ENOUGH", "OUTCOMES", "RULE", "SOURCES", "bradley_terry",
           "counts", "next_pair", "pool", "ranking", "rankings", "undo", "vote"]
