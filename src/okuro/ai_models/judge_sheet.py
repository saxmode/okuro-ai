# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The JUDGE SHEET on a Made result (owner 2026-11-04, paraphrased: judge the models,
#          in normal okuro and inside an isolation, to understand their strengths and
#          weaknesses). Quick taps per criterion on a three-step scale (good /
#          ok / poor, skippable), free tags, the existing note. The criteria per
#          Made kind are DATA (judge_criteria.json), never code. Stored on the
#          result as ``meta.judge`` {criteria: {id: step}, tags: [..], at},
#          written by ONE SQL statement (json_set / json_remove on the row) —
#          no read-modify-write, so a thumb, a note or a compare pick given
#          in between is never lost. The thumbs stay what they are
#          (``meta.rating``, better.rate): the sheet shows them as its
#          "Overall" row and the strengths read them as that criterion.
#          STRENGTHS / WEAKNESSES per model (the Models tab): per (model, Made
#          kind, criterion) counts and shares, the top lines in plain words with
#          example results, "not enough judged yet (n)" under the rule. The
#          model of a result is make.model_of (the one reader); everything is
#          read in the running scope's store (assets store.get_db: inside an
#          isolation its own only).
# index:
#   CRITERIA_FILE / OVERALL / RULE / NOT_ENOUGH / TAG_MAX / TAGS_MAX
#   def criteria / criteria_for          (the data file, checked)
#   def judge                            (one atomic write of taps and / or tags)
#   def tags_used                        (autocomplete: every tag already used)
#   def judged_by_model                  (strengths / weaknesses per model)
# AGENT_HEADER_END -->
"""The judge sheet: criteria taps and tags on one result, and what they add up to."""

from __future__ import annotations

import json
import logging
import re
import time
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable, Optional

log = logging.getLogger("okuro.ai_models.judge_sheet")

#: The criteria per Made kind, as data (owner ask: "criteria sets as DATA").
CRITERIA_FILE = Path(__file__).with_name("judge_criteria.json")
#: The thumbs (``meta.rating``) read as one more criterion: up = good, down = poor.
OVERALL = {"id": "overall", "name": "Overall", "hint": "Your thumbs up / down on it."}
#: When a line is said, as data the page reads with every answer.
#:   min_judged — a criterion needs this many judged results before it is a line
#:   strong_share — share judged good at or above this: a strength
#:   weak_share — share judged poor at or above this: a weakness
#:   top — at most this many strengths and weaknesses per kind
#:   examples — at most this many example results per line
RULE = {"min_judged": 3, "strong_share": 0.6, "weak_share": 0.4, "top": 3, "examples": 4}
#: What a kind says while no criterion reaches ``min_judged``.
NOT_ENOUGH = "not enough judged yet ({n})"
STRONG_SAYS = "{name}: {k} of {n} judged good"
WEAK_SAYS = "{name}: {k} of {n} judged poor"
#: A tag is short; a result carries a handful.
TAG_MAX = 40
TAGS_MAX = 12

_ID = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_cache: dict[str, Any] = {}


class JudgeRefused(ValueError):
    """A tap the sheet cannot take (unknown criterion or step, a tag too long)."""


def _iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def criteria() -> dict:
    """``{scale: [{id, name}], kinds: {kind: [{id, name, hint}]}, kind_names,
    overall}``
    from :data:`CRITERIA_FILE` (re-read when the file changes). A criterion
    whose id is not ``[a-z][a-z0-9_]*`` or repeats in its kind is refused at
    load: the id is a JSON path on the result."""
    try:
        mtime = CRITERIA_FILE.stat().st_mtime
    except OSError as exc:
        raise RuntimeError(f"the judge criteria are missing: {CRITERIA_FILE}") from exc
    if _cache.get("mtime") == mtime:
        return _cache["data"]
    raw = json.loads(CRITERIA_FILE.read_text(encoding="utf-8"))
    scale = [{"id": str(s["id"]), "name": str(s.get("name") or s["id"])} for s in raw["scale"]]
    kinds: dict[str, list[dict]] = {}
    for kind, rows in (raw.get("kinds") or {}).items():
        seen: set[str] = set()
        out = []
        for r in rows:
            cid = str(r.get("id") or "")
            if not _ID.match(cid) or cid in seen or cid == OVERALL["id"]:
                raise RuntimeError(f"judge criteria: bad or repeated id {cid!r} in {kind!r}")
            seen.add(cid)
            out.append({"id": cid, "name": str(r.get("name") or cid), "hint": r.get("hint")})
        kinds[str(kind)] = out
    names = {str(k): str(v) for k, v in (raw.get("kind_names") or {}).items()}
    data = {"scale": scale, "kinds": kinds, "kind_names": names, "overall": dict(OVERALL)}
    _cache.update(mtime=mtime, data=data)
    return data


def criteria_for(kind: Optional[str]) -> list[dict]:
    """The criteria of one Made kind (picture, clip, voice, music …); [] = none."""
    return list(criteria()["kinds"].get(str(kind or ""), []))


def _steps() -> tuple[str, ...]:
    return tuple(s["id"] for s in criteria()["scale"])


def _clean_tags(tags: Iterable[Any]) -> list[str]:
    out: list[str] = []
    for t in tags:
        t = " ".join(str(t or "").split()).lower()
        if not t:
            continue
        if len(t) > TAG_MAX:
            raise JudgeRefused(f"a tag is at most {TAG_MAX} characters ({t[:20]!r}…)")
        if t not in out:
            out.append(t)
    if len(out) > TAGS_MAX:
        raise JudgeRefused(f"a result carries at most {TAGS_MAX} tags")
    return out


def _made_kind(row: dict) -> str:
    from okuro.media.made import _kind_of

    return _kind_of(row)


def judge(asset_id: str, *, criteria_taps: Optional[dict] = None,
          tags: Optional[list] = None, db: Any = None) -> dict:
    """Set (``"good" | "ok" | "poor"``) or clear (None) one or more criteria
    of this result, and / or replace its tags — ONE ``UPDATE`` of the row
    (json_remove + json_set on ``meta.judge``), so nothing else on the
    result is read back and written over. Refused (:class:`JudgeRefused`):
    a criterion its kind does not have, a step not on the scale, a bad tag.
    Raises ``KeyError`` for no such result. Returns ``{id, kind, judge}``."""
    from okuro.assets import store

    db = db or store.get_db()
    a = store.get_asset(asset_id, db=db)
    if not a:
        # inside an isolation, normal okuro's result is read there, never judged there
        store.refuse_if_normal([asset_id], db)
        raise KeyError(asset_id)
    kind = _made_kind(a)
    allowed = {c["id"] for c in criteria_for(kind)}
    steps = _steps()
    sets: list[tuple[str, Any]] = []
    removes: list[str] = []
    for cid, step in (criteria_taps or {}).items():
        cid = str(cid)
        if cid not in allowed:
            raise JudgeRefused(f"{cid!r} is not a criterion of a {kind}")
        if step is None or step == "":
            removes.append(f"$.judge.criteria.{cid}")
        elif step in steps:
            sets.append((f"$.judge.criteria.{cid}", step))
        else:
            raise JudgeRefused(f"a criterion is {' / '.join(steps)} (or cleared), not {step!r}")
    if tags is not None:
        sets.append(("$.judge.tags", json.dumps(_clean_tags(tags))))
    if not sets and not removes:
        return {"id": asset_id, "kind": kind, "judge": (a.get("meta") or {}).get("judge")}
    sets.append(("$.judge.at", _iso()))
    expr = "COALESCE(meta, '{}')"
    args: list[Any] = []
    if removes:
        expr = f"json_remove({expr}, {', '.join('?' for _ in removes)})"
        args += removes
    pairs = []
    for path, value in sets:
        # the tags are a JSON array; every other value is a plain string
        pairs.append("?, json(?)" if path == "$.judge.tags" else "?, ?")
        args += [path, value]
    expr = f"json_set({expr}, {', '.join(pairs)})"
    with db.transaction():
        db.execute(f"UPDATE assets SET meta = {expr} WHERE id = ?", (*args, str(asset_id)))
    got = store.get_asset(asset_id, db=db) or {}
    return {"id": asset_id, "kind": kind, "judge": (got.get("meta") or {}).get("judge")}


def tags_used(*, db: Any = None, limit: int = 200) -> list[dict]:
    """``[{tag, n}]`` — every judge-sheet tag on a result in the running
    scope's store, most used first (the sheet's autocomplete)."""
    from okuro.assets import store

    db = db or store.get_db()
    try:
        rows = db.fetchall(
            "SELECT j.value AS tag, COUNT(*) AS n FROM assets a, "
            "json_each(a.meta, '$.judge.tags') j GROUP BY j.value "
            "ORDER BY n DESC, j.value LIMIT ?", (int(limit),))
    except Exception as exc:  # noqa: BLE001 — no store: nothing used yet
        log.debug("judge tags unreadable: %s", exc)
        return []
    return [{"tag": r["tag"], "n": int(r["n"])} for r in rows if isinstance(r["tag"], str)]


#: A row's store tags in one column (Made's kind reads them: :func:`tags_of`).
TAGS_SQL = ("(SELECT group_concat(t.tag, char(31)) FROM asset_tags t "
            "WHERE t.asset_id = a.id) AS tags")


def tags_of(row: dict) -> list[str]:
    """The store tags of a row read with :data:`TAGS_SQL` (or a list)."""
    got = row.get("tags")
    if isinstance(got, list):
        return got
    return [t for t in str(got or "").split("\x1f") if t]


def _rows(db) -> list[dict]:
    """Every Made result (Made's filters: no test render, no input, no other
    tool's) the owner judged on the sheet or thumbed."""
    from okuro.media.made import _MADE, _NOT_TEST

    return db.fetchall(
        f"SELECT a.id, a.kind, a.meta, {TAGS_SQL} FROM assets a "
        f"WHERE {_MADE} AND {_NOT_TEST} AND (json_extract(a.meta, '$.judge') IS NOT NULL "
        "OR json_extract(a.meta, '$.rating') IN (1, -1))")


def _loads(text: Any) -> dict:
    try:
        got = json.loads(text) if isinstance(text, str) else text
    except (TypeError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def _lines(stats: dict[str, dict], names: dict[str, str], *, good: bool) -> list[dict]:
    """The strengths (``good``) or weaknesses of one (model, kind), best
    evidence first: share, then how many were judged."""
    rule = RULE
    key, share_min, says = (("good", rule["strong_share"], STRONG_SAYS) if good
                            else ("poor", rule["weak_share"], WEAK_SAYS))
    out = []
    for cid, s in stats.items():
        n = s["n"]
        if n < rule["min_judged"] or not n:
            continue
        share = s[key] / n
        if share < share_min:
            continue
        out.append({"criterion": cid, "name": names.get(cid, cid), "k": s[key], "n": n,
                    "share": round(share, 3),
                    "says": says.format(name=names.get(cid, cid), k=s[key], n=n),
                    "examples": s["examples"][key][:rule["examples"]]})
    out.sort(key=lambda x: (-x["share"], -x["n"], x["name"]))
    return out[:rule["top"]]


def judged_by_model(*, db: Any = None) -> dict:
    """``{rule, models: {model: {model, name, kinds: {kind: {judged, criteria:
    [{criterion, name, good, ok, poor, n, enough}], strengths, weaknesses,
    tags: [{tag, n}], says}}}}}`` — the owner's own taps and thumbs added up per model and
    Made kind. ``says`` is :data:`NOT_ENOUGH` while no criterion reaches
    ``RULE["min_judged"]``, else None. Never a number not counted from a
    result; a result naming no model is left out (nothing to credit)."""
    from okuro.assets import store
    from okuro.media.make import engine_name, model_named

    db = db or store.get_db()
    try:
        rows = _rows(db)
    except Exception as exc:  # noqa: BLE001 — no store: nothing judged
        log.debug("judged results unreadable: %s", exc)
        rows = []
    # (model, kind) -> criterion -> stats; examples newest judged first
    acc: dict[tuple, dict] = defaultdict(dict)
    judged: dict[tuple, int] = defaultdict(int)
    tags: dict[tuple, dict] = defaultdict(lambda: defaultdict(int))
    named: dict[str, str] = {}
    memo: dict[str, Optional[str]] = {}

    def _name(m: str) -> Optional[str]:
        if m not in memo:
            try:
                memo[m] = engine_name(m)
            except Exception:  # noqa: BLE001 — a name never breaks the sheet
                memo[m] = None
        return memo[m]

    def _when(meta: dict) -> str:
        sheet = meta.get("judge") if isinstance(meta.get("judge"), dict) else {}
        return str(sheet.get("at") or meta.get("rated_at") or "")

    parsed = sorted(((r, _loads(r["meta"])) for r in rows), key=lambda rm: _when(rm[1]),
                    reverse=True)
    for r, meta in parsed:
        who = model_named({"meta": meta}, name=_name)
        model = who["id"]
        if not model:
            continue
        named[model] = who["name"]
        kind = _made_kind({"kind": r["kind"], "meta": meta, "tags": tags_of(r)})
        key = (model, kind)
        sheet = meta.get("judge") if isinstance(meta.get("judge"), dict) else {}
        taps = dict(sheet.get("criteria") or {}) if isinstance(sheet.get("criteria"), dict) else {}
        if meta.get("rating") in (1, -1):
            taps[OVERALL["id"]] = "good" if meta["rating"] == 1 else "poor"
        counted = False
        for cid, step in taps.items():
            if step not in ("good", "ok", "poor"):
                continue
            s = acc[key].setdefault(cid, {"good": 0, "ok": 0, "poor": 0, "n": 0,
                                          "examples": {"good": [], "poor": []}})
            s[step] += 1
            s["n"] += 1
            if step in s["examples"]:
                s["examples"][step].append(r["id"])
            counted = True
        for t in sheet.get("tags") or []:
            if isinstance(t, str):
                tags[key][t] += 1
                counted = True
        if counted:
            judged[key] += 1
    models: dict[str, dict] = {}
    for key in sorted(set(acc) | set(tags), key=lambda k: (k[0], k[1])):
        model, kind = key
        names = {OVERALL["id"]: OVERALL["name"],
                 **{c["id"]: c["name"] for c in criteria_for(kind)}}
        order = [OVERALL["id"], *(c["id"] for c in criteria_for(kind))]
        stats = acc.get(key, {})
        rows_out = [{"criterion": cid, "name": names.get(cid, cid),
                     **{k: stats[cid][k] for k in ("good", "ok", "poor", "n")},
                     "enough": stats[cid]["n"] >= RULE["min_judged"]}
                    for cid in sorted(stats, key=lambda c: (order.index(c) if c in order
                                                            else len(order), c))]
        enough = any(x["enough"] for x in rows_out)
        strong = _lines(stats, names, good=True) if enough else []
        weak = [x for x in (_lines(stats, names, good=False) if enough else [])
                if x["criterion"] not in {y["criterion"] for y in strong}]
        models.setdefault(model, {"model": model, "name": named.get(model, model),
                                  "kinds": {}})["kinds"][kind] = {
            "kind": kind, "judged": judged.get(key, 0), "criteria": rows_out,
            "strengths": strong, "weaknesses": weak,
            "tags": [{"tag": t, "n": n} for t, n in sorted(tags.get(key, {}).items(),
                                                          key=lambda kv: (-kv[1], kv[0]))][:8],
            "says": None if enough else NOT_ENOUGH.format(n=judged.get(key, 0)),
        }
    return {"rule": dict(RULE), "models": models}


__all__ = ["CRITERIA_FILE", "JudgeRefused", "NOT_ENOUGH", "OVERALL", "RULE", "STRONG_SAYS",
           "TAGS_MAX", "TAGS_SQL", "TAG_MAX", "WEAK_SAYS", "criteria", "criteria_for", "judge",
           "judged_by_model", "tags_of", "tags_used"]
