# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: MADE RUNS — one click's results as ONE group (owner 2026-11-04: "the
#          images should be grouped by run … inside the runs by the model …
#          the views need to be lazy loading … the lightbox shows only what is
#          loaded"). A RUN is what one click made: a Make job (any count, its
#          paused rest and its retries), a "More of this" request (all its
#          takes), a several-model make ("Try other models", model chips) or a
#          list run. Read at query time from the links that already exist, in
#          the running scope's store (an isolation keeps its own): list runs
#          through prompt_set_rows (said yes to), a several-model make through
#          meta.run.compare.group (the item's OWN make — the original that
#          joined through compare_in stays in its own run), a Make job and its
#          takes through make_jobs (asset_ids, retry_of, variant.group; a job
#          Made answered with an item it had — served "made" — made nothing),
#          a model's test batch through its jobs' batch id (mode "test",
#          settings.compare — the id recipes.verdicts reads).
#          A result with no link is a run of one. Runs come newest first (the
#          time of their newest result), inside a run its models in the order
#          they first come, inside a model the run's own order.
#          RUN NAMES (owner 2026-11-17): a run of several results has a
#          neutral fantasy name themed by its words (media/run_names), read
#          over the WHOLE store so a filter never renames it; a model's name
#          never names a run — the models are in its details.
#          Inside an isolation the view reads its own store AND normal okuro's
#          (read through, media/made_scope): each store's results join runs
#          by that store's links; a key both hold is one run.
# index:
#   KINDS / MODEL_SQL      (the model of a result — the SQL of make.model_of)
#   NAMED_MIN              (results a run needs to be listed by name)
#   class Member / Run
#   def index              (the filtered view as runs, in display order)
#   def named              (every run of several results, by name, newest first)
#   def member_ids         (one run's results over the whole store — Made's
#                           "run:<key>" scope, media/made_folders.RUN)
#   def details            (one run: name, when, its models, its prompts to reuse)
#   def sequence           (the view as (run, id) entries: run -> model -> item)
#   def page               (cursor paging of runs: keyset on (made at, run key))
#   def run_items          (one run's results, a page after an id)
#   def run_ids            (every result of one run, with its model)
#   def neighbours         (the lightbox's place in the WHOLE view: prev/next,
#                           N of TOTAL, the place in its run, the runs around)
#   def flat_neighbours    (the same in one continuous stream, list order)
# AGENT_HEADER_END -->
"""Made runs: one click's results as one group, served a page at a time."""

from __future__ import annotations

import base64
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Optional

log = logging.getLogger("okuro.media.made_runs")

#: Run kinds, as the key's prefix: "<kind>:<ref>".
LIST, COMPARE, MORE, BATCH, JOB, ITEM = "list", "compare", "more", "batch", "job", "item"
KINDS = (LIST, COMPARE, MORE, BATCH, JOB, ITEM)

#: The model that made a result, over ``assets a`` — make.model_of's reading
#: (pick, else the run's model, else the request's engine) in SQL, so a whole
#: view is grouped without parsing every record in Python. A test holds the
#: two readings equal.
MODEL_SQL = ("COALESCE(json_extract(a.meta, '$.run.pick.model'), "
             "json_extract(a.meta, '$.run.model_ref'), json_extract(a.meta, '$.recipe.engine'))")

#: The person's words of a result, over ``assets a`` — make.user_words_of
#: without a list row's own words (enough to theme a run's name).
WORDS_SQL = ("COALESCE(json_extract(a.meta, '$.run.prompt.words'), "
             "json_extract(a.meta, '$.recipe.words'), json_extract(a.meta, '$.prompt'))")

#: A run is listed by name (Made's Runs, a run's group) from this many results.
NAMED_MIN = 2

#: A run's kind in the person's words (its details).
KIND_WORDS = {LIST: "list run", COMPARE: "several models", MORE: "More of this",
              BATCH: "test batch", JOB: "Make", ITEM: "one result"}

#: Runs per page, results shown per run on a page, results per page of one run.
RUNS_PAGE = 24
PREVIEW = 12
RUN_PAGE = 48
MAX_RUNS_PAGE = 100
MAX_RUN_PAGE = 200


@dataclass
class Member:
    id: str
    model: Optional[str]
    #: the place in its run (list row, compare index, take, job order)
    pos: tuple


@dataclass
class Run:
    key: str
    kind: str
    ref: str
    #: when its newest result (in this view) was made, "YYYY-MM-DDTHH:MM:SS"
    at: str = ""
    members: list[Member] = field(default_factory=list)
    #: how many results the run asked for, when its link says (a take's total)
    total: Optional[int] = None


def _when(t: Any) -> str:
    """One sortable form of every time a result carries ("…T…Z", SQL "… …")."""
    return str(t or "")[:19].replace(" ", "T")


def _rows(where: str, params: list, db: Any) -> list[dict]:
    from okuro.media import made

    return [dict(r) for r in db.fetchall(
        f"SELECT a.id, a.rowid AS rid, {made.MADE_AT_SQL} AS t, {MODEL_SQL} AS model, "
        "json_extract(a.meta, '$.run.compare.group') AS cg, "
        "json_extract(a.meta, '$.run.compare.index') AS ci, "
        "json_extract(a.meta, '$.run.compare.total') AS ct "
        f"FROM assets a WHERE {where}", tuple(params))]


def _list_links(db: Any) -> list[dict]:
    """Every result a list run said yes to holds: (asset, run, first row, the
    row's model). A store without Prompt Sets yet has none."""
    try:
        return [dict(r) for r in db.fetchall(
            "SELECT w.asset_id, w.run_id, MIN(w.idx) AS idx, w.engine FROM prompt_set_rows w "
            "JOIN prompt_set_runs r ON r.id = w.run_id "
            "WHERE w.asset_id IS NOT NULL AND r.state != 'proposed' "
            "GROUP BY w.asset_id, w.run_id")]
    except Exception as exc:  # noqa: BLE001 — no table yet: no list run
        log.debug("made runs: list links not read: %s", exc)
        return []


def _job_links(db: Any) -> list[dict]:
    """Every result a Make job made, with what ties the job to its click: the
    request's first job (``retry_of`` — a retry, a paused count's rest), a
    "More of this" group, a test batch (a test job's ``settings.compare``).
    Jobs of a list row or a several-model make are left to those links; a job
    Made answered with an item it had made nothing."""
    try:
        rows = db.fetchall(
            "SELECT m.id, json_extract(m.data, '$.retry_of') AS root, "
            "json_extract(m.data, '$.variant.group') AS vg, "
            "json_extract(m.data, '$.variant.index') AS vi, "
            "json_extract(m.data, '$.variant.total') AS vt, "
            "CASE WHEN json_extract(m.data, '$.mode') = 'test' "
            "THEN json_extract(m.data, '$.settings.compare') END AS batch, "
            "json_extract(m.data, '$.created_at') AS ca, j.key AS k, j.value AS asset_id "
            "FROM make_jobs m, json_each(m.data, '$.asset_ids') j "
            "WHERE json_extract(m.data, '$.set_row') IS NULL "
            "AND json_extract(m.data, '$.compare') IS NULL "
            "AND COALESCE(json_extract(m.data, '$.served'), '') != 'made'")
    except Exception as exc:  # noqa: BLE001 — no make_jobs in this store yet
        log.debug("made runs: job links not read: %s", exc)
        return []
    return [dict(r) for r in rows]


def index(*, filter_id: str = "all", q: Optional[str] = None, folder: Optional[str] = None,
          tries: Optional[str] = None, db: Any = None) -> list[Run]:
    """The filtered view (Made's own filter, words, folder or Tries) as runs,
    in display order: newest run first (its newest result), ties by key. A
    run holds only the results the view shows; a result a list run was served
    is in that run too (a result can be in several runs). Inside an
    isolation: its own runs AND normal okuro's (read through — each store's
    results by its own links; a key both hold is one run). Raises
    ``KeyError`` for an unknown filter."""
    from okuro.assets import store
    from okuro.media import made

    db = db or store.get_db()
    runs: dict[str, Run] = {}
    for d, _normal, where, params in made.views(filter_id, q, folder, tries, db=db):
        for run in _index_store(_rows(where, params, d), d):
            have = runs.get(run.key)
            if have is None:
                runs[run.key] = run
                continue
            ids = {m.id for m in have.members}
            have.members += [m for m in run.members if m.id not in ids]
            have.at = max(have.at, run.at)
            if run.total is not None:
                have.total = max(have.total or 0, run.total)
    for run in runs.values():
        _order(run)
    return sorted(runs.values(), key=lambda x: (x.at, x.key), reverse=True)


def _index_store(rows: list[dict], db: Any) -> list[Run]:
    """One store's view rows as runs, by that store's own links (unordered)."""
    by_id = {r["id"]: r for r in rows}
    runs: dict[str, Run] = {}
    homed: set[str] = set()
    placed: set[tuple[str, str]] = set()

    def join(kind: str, ref: str, asset_id: str, pos: tuple, model: Optional[str] = None,
             total: Optional[int] = None) -> None:
        row = by_id.get(asset_id)
        if row is None:
            return
        key = f"{kind}:{ref}"
        if (key, asset_id) in placed:
            return
        placed.add((key, asset_id))
        run = runs.get(key)
        if run is None:
            run = runs[key] = Run(key=key, kind=kind, ref=ref)
        run.members.append(Member(asset_id, model if model is not None else row["model"], pos))
        run.at = max(run.at, _when(row["t"]))
        if total is not None:
            run.total = max(run.total or 0, int(total))
        homed.add(asset_id)

    for link in _list_links(db):
        join(LIST, str(link["run_id"]), str(link["asset_id"]), (int(link["idx"] or 0),),
             model=link.get("engine") or None)
    for r in rows:
        if r["cg"]:
            join(COMPARE, str(r["cg"]), r["id"], (int(r["ci"] or 0), _when(r["t"]), int(r["rid"])),
                 total=r["ct"])
    for link in _job_links(db):
        aid = str(link["asset_id"])
        if link["vg"]:
            join(MORE, str(link["vg"]), aid, (int(link["vi"] or 0), int(link["k"] or 0)),
                 total=link["vt"])
        elif isinstance(link["batch"], str) and link["batch"]:
            join(BATCH, link["batch"], aid, (_when(link["ca"]), str(link["id"]), int(link["k"] or 0)))
        else:
            join(JOB, str(link["root"] or link["id"]), aid,
                 (_when(link["ca"]), str(link["id"]), int(link["k"] or 0)))
    for r in rows:
        if r["id"] not in homed:
            join(ITEM, r["id"], r["id"], ())
    return list(runs.values())


def _order(run: Run) -> None:
    """A run's results: its models in the order they first come, inside a
    model the run's own order (row, index, take, job)."""
    run.members.sort(key=lambda m: (m.pos, m.id))
    rank: dict[Optional[str], int] = {}
    for m in run.members:
        rank.setdefault(m.model, len(rank))
    run.members.sort(key=lambda m: (rank[m.model], m.pos, m.id))


def sequence(runs: list[Run]) -> list[tuple[str, str]]:
    """The view as the lightbox walks it: (run key, result id), run -> model -> item."""
    return [(run.key, m.id) for run in runs for m in run.members]


# --- run names (media/run_names): the whole store's, never a view's --------------------

def _words(ids: list[str], db: Any) -> dict[str, str]:
    """result id -> the person's words (WORDS_SQL), for the ids that have some."""
    from okuro.media.made_scope import by_ids

    if not ids:
        return {}
    # the scope's store, then (inside an isolation) normal okuro's read through
    rows = by_ids(ids, db, cols=f"a.id, {WORDS_SQL} AS w").values()
    return {r["id"]: r["w"] for r in rows if r["w"]}


def _names(runs: list[Run], db: Any) -> dict[str, str]:
    """``{key: name}`` of every run of NAMED_MIN+ results among ``runs`` (the
    WHOLE store's index — a view's would rename a run as its filter changes)."""
    from okuro.media import run_names

    listed = [r for r in runs if len(r.members) >= NAMED_MIN]
    words = _words([m.id for r in listed for m in r.members], db)
    return run_names.names((r.key, r.at, [words.get(m.id) for m in r.members]) for r in listed)


def _name_of(run: Run, names: dict[str, str], db: Any) -> str:
    """A run's name: its listed one, else (a run of one) one no listed run holds."""
    from okuro.media import run_names

    if run.key in names:
        return names[run.key]
    words = _words([m.id for m in run.members], db)
    return run_names.name(run.key, [words.get(m.id) for m in run.members], set(names.values()))


def named(*, db: Any = None) -> list[dict]:
    """Every run of NAMED_MIN+ results in the whole store, newest first:
    ``[{key, kind, name, count, latest}]`` — Made's Runs, beside its folders.
    ``latest`` = when its newest result was made (UTC, "…Z")."""
    from okuro.assets import store

    db = db or store.get_db()
    runs = index(db=db)
    names = _names(runs, db)
    return [{"key": r.key, "kind": r.kind, "name": names[r.key], "count": len(r.members),
             "latest": f"{r.at}Z" if r.at else None}
            for r in runs if r.key in names]


def member_ids(key: str, *, db: Any = None) -> list[str]:
    """One run's results over the whole store, in its order (``[]`` = no such
    run) — what Made's ``run:<key>`` scope holds (made_folders.scope_sql)."""
    from okuro.assets import store

    run = _find(index(db=db or store.get_db()), key)
    return [m.id for m in run.members] if run else []


def details(key: str, *, db: Any = None) -> Optional[dict]:
    """One run as its details show it (owner 2026-11-17: "in the run details,
    it should have the details about the models … the prompts that have been
    used, I need to be able to reuse them"): ``{key, kind, kind_words, name,
    made_at, first_at, count, models, prompts}``. ``models`` = each model
    named as every page names it (make.model_named), in the run's order, with
    how many it made, at which quality and which Recipe version(s);
    ``prompts`` = each distinct prompt the person gave (make.user_words_of —
    never what a model got), in order, with how many results it made and
    ``from`` = the first of them (Make's "Open in Make" fills the box from
    it). None when the store holds no such run."""
    from okuro.assets import store
    from okuro.media import make
    from okuro.media.made import _memo
    from okuro.media.made_scope import by_ids

    db = db or store.get_db()
    runs = index(db=db)
    run = _find(runs, key)
    if run is None:
        return None
    ids = [m.id for m in run.members]
    rows = {aid: store._row_to_dict(r) for aid, r in by_ids(ids, db).items()}
    memo: dict = {}
    models: dict[Optional[str], dict] = {}
    prompts: dict[str, dict] = {}
    times: list[str] = []
    for aid in ids:
        row = rows.get(aid)
        if row is None:
            continue
        meta = row.get("meta") or {}
        recipe, run_meta = meta.get("recipe") or {}, meta.get("run") or {}
        times.append(_when(recipe.get("made_at") or meta.get("file_mtime") or row.get("created_at")))
        named = make.model_named(row, name=lambda x: _memo(memo, ("pick-name", x),
                                                           lambda: make.engine_name(x)))
        m = models.setdefault(named.get("id"), {**named, "count": 0, "quality": {}, "versions": []})
        m["count"] += 1
        if recipe.get("quality"):
            m["quality"][recipe["quality"]] = m["quality"].get(recipe["quality"], 0) + 1
        version = run_meta.get("recipe_version")
        if version is not None and version not in m["versions"]:
            m["versions"].append(version)
        words = make.user_words_of(row)
        if words:
            p = prompts.setdefault(words.strip(), {"words": words.strip(), "count": 0, "from": aid,
                                                   "ability": recipe.get("ability")})
            p["count"] += 1
    times = sorted(t for t in times if t)
    return {
        "key": run.key, "kind": run.kind, "kind_words": KIND_WORDS.get(run.kind, run.kind),
        "name": _name_of(run, _names(runs, db), db),
        "made_at": f"{times[-1]}Z" if times else None, "first_at": f"{times[0]}Z" if times else None,
        "count": len(ids), "models": list(models.values()), "prompts": list(prompts.values()),
    }


# --- cursors: opaque to the page, a keyset underneath ----------------------------

def _encode(value: list) -> str:
    return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")


def _decode(cursor: Optional[str]) -> Optional[list]:
    if not cursor:
        return None
    try:
        pad = "=" * (-len(cursor) % 4)
        value = json.loads(base64.urlsafe_b64decode(cursor + pad).decode())
    except (ValueError, TypeError) as exc:
        raise ValueError("that page marker is not one Made gave") from exc
    if not isinstance(value, list) or len(value) != 2:
        raise ValueError("that page marker is not one Made gave")
    return value


# --- what the page reads ------------------------------------------------------------

def _models(run: Run, memo: dict) -> list[dict]:
    """The run's models in its order, each named as every page names it
    (make.model_named, THE one reader — fed the model id), with its count."""
    from okuro.media import make
    from okuro.media.made import _memo

    out: list[dict] = []
    seen: dict[Optional[str], dict] = {}
    for m in run.members:
        hit = seen.get(m.model)
        if hit is None:
            named = make.model_named(
                {"meta": {"run": {"model_ref": m.model}}},
                name=lambda x: _memo(memo, ("pick-name", x), lambda: make.engine_name(x)))
            hit = seen[m.model] = {**named, "count": 0}
            out.append(hit)
        hit["count"] += 1
    return out


def _view(run: Run, items: list[dict], nxt: Optional[str], memo: dict,
          groups: dict[str, dict], name: Optional[str] = None) -> dict:
    return {
        # every time in the store is UTC; the name: a run of several (run_names)
        "key": run.key, "kind": run.kind, "ref": run.ref, "name": name,
        "made_at": f"{run.at}Z" if run.at else None,
        "count": len(run.members), "total": run.total,
        "models": _models(run, memo), "items": items, "next": nxt,
        # a list run's own summary (its words, sets, state — the group view's)
        "group": groups.get(run.ref) if run.kind == LIST else None,
    }


def _after(members: list[Member], cursor: Optional[str]) -> int:
    """Where a page of one run starts: after the result the marker names
    (its place, should that result have left the run)."""
    mark = _decode(cursor)
    if mark is None:
        return 0
    at, last = mark
    for i, m in enumerate(members):
        if m.id == last:
            return i + 1
    return max(0, int(at) + 1) if isinstance(at, int) else 0


def _slice(members: list[Member], start: int, limit: int) -> tuple[list[Member], Optional[str]]:
    """``limit`` results from ``start``, and the marker after them (None at the end)."""
    part = members[start:start + limit]
    if not part or start + len(part) >= len(members):
        return part, None
    return part, _encode([start + len(part) - 1, part[-1].id])


def page(*, filter_id: str = "all", q: Optional[str] = None, folder: Optional[str] = None,
         tries: Optional[str] = None, cursor: Optional[str] = None, limit: int = RUNS_PAGE,
         preview: int = PREVIEW, db: Any = None) -> dict:
    """One page of the view's runs, after ``cursor`` (the last run of the
    page before: its made-at and key — a keyset, so a run made meanwhile
    never shifts a page). Each run carries its first ``preview`` results
    (Made items) and a marker for the rest (:func:`run_items`).
    ``{"runs", "next", "runs_total", "total" (results in the view),
    "entries" (the sequence's length: N of TOTAL)}``. Raises ``KeyError``
    for an unknown filter, ``ValueError`` for a marker Made did not give."""
    from okuro.assets import store
    from okuro.media import made

    db = db or store.get_db()
    runs = index(filter_id=filter_id, q=q, folder=folder, tries=tries, db=db)
    mark = _decode(cursor)
    start = 0
    if mark is not None:
        after = (str(mark[0]), str(mark[1]))
        start = next((i for i, r in enumerate(runs) if (r.at, r.key) < after), len(runs))
    limit = max(1, min(int(limit), MAX_RUNS_PAGE))
    shown = runs[start:start + limit]
    nxt = _encode([shown[-1].at, shown[-1].key]) if shown and start + limit < len(runs) else None
    preview = max(1, min(int(preview), MAX_RUN_PAGE))
    parts = {r.key: _slice(r.members, 0, preview) for r in shown}
    memo: dict = {}
    items = {it["id"]: it for it in made.items_of(
        [m.id for part, _ in parts.values() for m in part], db=db, memo=memo)}
    groups = made.set_groups({r.ref for r in shown if r.kind == LIST}, db=db)
    # names over the whole store: a filter or a folder never renames a run —
    # nor hides its name when the view shows one of its results (a run of one
    # result, ITEM, never has one)
    names = _names(index(db=db), db) if any(r.kind != ITEM for r in shown) else {}
    out = []
    for r in shown:
        part, more = parts[r.key]
        out.append(_view(r, [items[m.id] for m in part if m.id in items], more, memo, groups,
                         names.get(r.key)))
    ids = {m.id for r in runs for m in r.members}
    return {"runs": out, "next": nxt, "runs_total": len(runs), "total": len(ids),
            "entries": sum(len(r.members) for r in runs)}


def _find(runs: list[Run], key: str) -> Optional[Run]:
    return next((r for r in runs if r.key == key), None)


def run_items(key: str, *, filter_id: str = "all", q: Optional[str] = None,
              folder: Optional[str] = None, tries: Optional[str] = None,
              cursor: Optional[str] = None, limit: int = RUN_PAGE, db: Any = None) -> Optional[dict]:
    """One run's results in the view, a page after ``cursor`` (the last
    result loaded): ``{"key", "count", "items", "next"}``. None when the view
    holds no such run."""
    from okuro.assets import store
    from okuro.media import made

    db = db or store.get_db()
    run = _find(index(filter_id=filter_id, q=q, folder=folder, tries=tries, db=db), key)
    if run is None:
        return None
    part, nxt = _slice(run.members, _after(run.members, cursor),
                       max(1, min(int(limit), MAX_RUN_PAGE)))
    return {"key": run.key, "count": len(run.members),
            "items": made.items_of([m.id for m in part], db=db), "next": nxt}


def run_ids(key: str, *, filter_id: str = "all", q: Optional[str] = None,
            folder: Optional[str] = None, tries: Optional[str] = None,
            db: Any = None) -> Optional[dict]:
    """Every result of one run in the view, in its order, and the model of
    each (``{ids, models}``, as a folder's — what a selection or a drop of
    the run moves). None when the view holds no such run."""
    from okuro.assets import store

    db = db or store.get_db()
    run = _find(index(filter_id=filter_id, q=q, folder=folder, tries=tries, db=db), key)
    if run is None:
        return None
    return {"ids": [m.id for m in run.members],
            "models": {m.id: m.model for m in run.members if m.model}}


def _entry(runs: list[Run], seq: list[tuple[str, str]], i: int) -> dict:
    run_key, asset_id = seq[i % len(seq)]
    return {"run": run_key, "id": asset_id}


def neighbours(asset_id: str, *, run: Optional[str] = None, filter_id: str = "all",
               q: Optional[str] = None, folder: Optional[str] = None,
               tries: Optional[str] = None, db: Any = None) -> dict:
    """The lightbox's place in the WHOLE view (loaded or not), in display
    order: ``{"index", "total", "at", "prev", "next" (wrapping, as the
    lightbox's own pager), "run": {key, kind, index, count}, "runs": {index,
    count, prev, next} (the first result of the run before / after)}``. The
    entry is ``(run, asset_id)``; without ``run``, or when that run does not
    hold it, the first run that does. ``index`` None (and nothing else but
    ``total``) when the view does not show the result."""
    from okuro.assets import store

    db = db or store.get_db()
    runs = index(filter_id=filter_id, q=q, folder=folder, tries=tries, db=db)
    seq = sequence(runs)
    total = len(seq)
    i = next((k for k, e in enumerate(seq) if e == (run, asset_id)), None) if run else None
    if i is None:
        i = next((k for k, e in enumerate(seq) if e[1] == asset_id), None)
    if i is None:
        return {"index": None, "total": total}
    key = seq[i][0]
    starts: list[int] = []
    n = 0
    for r in runs:
        starts.append(n)
        n += len(r.members)
    ri = next(k for k, r in enumerate(runs) if r.key == key)
    here = runs[ri]
    return {
        "index": i, "total": total, "at": _entry(runs, seq, i),
        "prev": _entry(runs, seq, i - 1), "next": _entry(runs, seq, i + 1),
        "run": {"key": key, "kind": here.kind, "index": i - starts[ri], "count": len(here.members)},
        "runs": {"index": ri, "count": len(runs),
                 "prev": _entry(runs, seq, starts[(ri - 1) % len(runs)]),
                 "next": _entry(runs, seq, starts[(ri + 1) % len(runs)])},
    }


def flat_neighbours(asset_id: str, *, filter_id: str = "all", q: Optional[str] = None,
                    folder: Optional[str] = None, tries: Optional[str] = None,
                    db: Any = None) -> dict:
    """The lightbox's place in the view as ONE continuous stream, newest
    first — Made's list order (made.list_made), no runs (owner 2026-11-05:
    "one continuous stream of images, no separation if no grouping is
    activated"): ``{"index", "total", "at", "prev", "next"}`` (wrapping);
    ``index`` None (and ``total``) when the view does not show it."""
    from okuro.assets import store
    from okuro.media import made

    db = db or store.get_db()
    # list_made's order: inside an isolation its own and normal okuro's, merged
    ids = [r["id"] for r in made.merged(made.views(filter_id, q, folder, tries, db=db), cols="a.id")]
    total = len(ids)
    i = next((k for k, x in enumerate(ids) if x == asset_id), None)
    if i is None:
        return {"index": None, "total": total}
    at = lambda k: {"run": None, "id": ids[k % total]}  # noqa: E731
    return {"index": i, "total": total, "at": at(i), "prev": at(i - 1), "next": at(i + 1)}


__all__ = ["BATCH", "COMPARE", "ITEM", "JOB", "KINDS", "KIND_WORDS", "LIST", "MODEL_SQL", "MORE",
           "Member", "NAMED_MIN", "Run", "WORDS_SQL", "details", "flat_neighbours", "index",
           "member_ids", "named", "neighbours", "page", "run_ids", "run_items", "sequence"]
