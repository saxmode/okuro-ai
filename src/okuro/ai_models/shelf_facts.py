# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The model shelf's FACTS per (Module, model) — okuro-produce plan
#          4697741f M3; owner decisions a53b0c2e (a shelf per Module + a Models
#          page), 53352c1a (kinds), d4d2e134 (3) (the favourite nudge: okuro
#          SUGGESTS, never switches). What M4 draws, read only from records:
#          good-at from the model's RESEARCH REPORT through a Recipe <-> report
#          link (data, each line checked against the report's text — never
#          invented, no language model at read time), the Recipe's own
#          weaknesses, the owner's thumbs split by the result's recorded kind,
#          the speed from THE ask-first reader (prompt_sets.propose.estimate:
#          per Recipe version after 3 measured runs, else per model, with its
#          basis words), the newest Made results, bench + favourites from the
#          shelf's store, WINS (owner actions only: a thumb up, an owner pick
#          inside a compare group) and the favourite NUDGE as data with a
#          30-day dismiss. No Module, model, kind or platform name here.
#          Results (thumbs, picks, last results) are read in the running
#          scope's store (:func:`_results` = run_results.here: inside an
#          isolation its own only); the catalog stays okuro.db's.
# index:
#   NOT_RESEARCHED / NO_LINES / NO_QUOTES / REPORT_HREF / KIND_NOT_RECORDED /
#   SPEED_UNKNOWN / NUDGE_RULE / NUDGE_SAYS / LAST_RESULTS / THUMB / COMPARE
#   def research_of / link_research / unlink_research / found_reports
#                              (the Recipe <-> report link: recipe_events rows;
#                               each line {text, section, anchor}, model shelf M4a)
#   def good_at_candidates / confirm_good_at / remove_good_at
#                              (M4a: lines QUOTED from the report okuro reads —
#                               ai_models/report_quotes — the owner confirms,
#                               trims or removes; "not researched yet" only
#                               without a report)
#   def speed_of               (THE ask-first reader, per quality)
#   def verdicts / compares    (the owner's thumbs and compare picks, one read;
#                               the model of a result is make.model_of, a
#                               compare's members are made._member's)
#   def ratings_by_kind / wins_by_kind / last_results
#   def module_facts / models  (GET .../modules/{id}/facts · GET .../models)
#   def nudges / dismiss_nudge (GET .../modules/{id}/nudges · the 30-day dismiss)
# AGENT_HEADER_END -->
"""Shelf facts: what okuro knows about each model of a Module, from records.

**Good at comes only from research.** A model's research report (the
onboarding's "Onboarding research …" artifact) is linked to its Recipe as
DATA: one ``recipe_events`` row (kind :data:`LINK_KIND`) naming the report
and the good-at lines taken from it. :func:`link_research` refuses a line the
report does not say (its words, ignoring case, spacing and markdown marks).
Nothing is read by a language model when the shelf is read. No linked report:
:data:`NOT_RESEARCHED` — or :data:`NO_LINES` when the records point at a
report nobody took lines from yet (:func:`found_reports`: the reports titled
like research of the tasks whose gates decided this Recipe).

**Lines are quoted** (model shelf M4a, owner decision A 2026-10-20 08:35):
:func:`good_at_candidates` offers the sentences of THE report a model has —
the linked one, else the newest the records point at — as exact substrings
with the section they stand in (``ai_models/report_quotes``); the owner
confirms or trims them (:func:`confirm_good_at`, the link's one writer). A
line is stored ``{text, section, anchor}``; a line stored as a plain string
before M4a is read as ``{text, None, None}``. ``href`` is the report's own
API URL (:data:`REPORT_HREF`): no web page opens one report by its id.

**Kinds are the result's own record.** Ratings and wins split by
``meta.run.pick.kind`` (what the make recorded); a result without one counts
under :data:`KIND_NOT_RECORDED` — never guessed.

**A win is an owner action**: a thumb up on a result (``meta.rating`` 1) or
the owner's pick inside a compare group (``meta.compare_picks``, one per
group, set by ``better.pick_in_compare``) — never a score. Each win names its
source.

**One reader of the model and of a compare** (model shelf M2): the model
that made a result is ``make.model_of`` — never a record field read here — and
a compare's members are the results Made shows in it (``made._member``: made
in the group, or joined it like the original of "Try other models").

**The nudge is data.** :data:`NUDGE_RULE` (readable by the page in every
answer): a model that won ``wins`` of the owner's last ``of`` compare picks
for a kind — counting only compares the favourite took part in, when the kind
has one — is suggested as the favourite, with the call that accepts it. It
never sets a favourite. A dismiss holds ``dismiss_days`` days (a Module event
row, kind :data:`DISMISS_KIND`).
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Optional
from urllib.parse import quote

log = logging.getLogger("okuro.ai_models.shelf_facts")

#: good-at when no research report is linked and the records point at none
NOT_RESEARCHED = "not researched yet"
#: good-at when a report exists (linked or found) but no line was taken from it
NO_LINES = "researched — nothing it is good at is taken from the report yet"
#: the candidates' words when the report holds no sentence to quote
NO_QUOTES = "the report holds no sentence okuro can quote"
#: where a report is read by its id: the task's artifact route (the only
#: route that serves one report; no web page opens a report by id)
REPORT_HREF = "/api/tasks/{task}/artifacts/{report}"
#: the row of results that recorded no kind (made before kinds, or unsure)
KIND_NOT_RECORDED = "kind not recorded"
#: the speed's words when nothing was measured — the model chips' own words
SPEED_UNKNOWN = "time unknown — never measured here"
#: the favourite nudge's rule, as data the page reads (owner decision d4d2e134 (3))
NUDGE_RULE = {"wins": 3, "of": 4, "dismiss_days": 30}
#: what a nudge says (the model's and the kind's names are data)
NUDGE_SAYS = "{model} won {wins} of {of} compares for {kind} — make it your favourite?"
#: the newest Made results a fact lists, by default and at most
LAST_RESULTS = 6
LAST_MAX = 24
#: a link holds at most this many good-at lines, each at most LINE_MAX characters
GOOD_AT_MAX = 8
LINE_MAX = 200
#: where a win came from
THUMB, COMPARE = "thumb", "compare"
#: the record rows (``recipe_events.kind``)
LINK_KIND = "research_link"
DISMISS_KIND = "nudge_dismissed"
QUALITIES = ("quick", "best")
#: an installed model is every engine row of the map but a removed one
_GONE = ("removed",)

#: Test seam: () -> now (UTC)
NOW: Optional[Callable[[], datetime]] = None


def _now() -> datetime:
    return NOW() if NOW is not None else datetime.now(timezone.utc)


def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(iso: Optional[str]) -> Optional[datetime]:
    if not iso:
        return None
    try:
        return datetime.strptime(str(iso), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _db(db=None):
    if db is not None:
        return db
    from okuro.db import get_db

    return get_db()


def _results(db=None):
    """The store of the Made results the shelf shows — thumbs, compare
    picks, last results (``run_results.here``): the running scope's own —
    inside an isolation its store only, outside okuro's (``db``). The
    catalog (Recipes, their events, reports) stays :func:`_db`'s."""
    from okuro.ai_models.run_results import here

    return here(db)


def _refused(why: str) -> Exception:
    from okuro.ai_models.model_shelf import ShelfRefused

    return ShelfRefused(why)


def _loads(text: Any, default):
    try:
        got = json.loads(text) if isinstance(text, str) else text
    except (TypeError, ValueError):
        return default
    return got if got is not None else default


# --- the Recipe <-> research report link ----------------------------------------------

def _plain(text: str) -> str:
    """Text as a line is compared with a report (``report_quotes.plain``:
    case, markdown marks and spacing ignored)."""
    from okuro.ai_models.report_quotes import plain

    return plain(text)


def _href(report: Optional[str], task: Optional[str]) -> Optional[str]:
    """The URL that serves the report (:data:`REPORT_HREF`), None for a
    report of no task."""
    if not report or not task:
        return None
    return REPORT_HREF.format(task=quote(str(task), safe=""), report=quote(str(report), safe=""))


def _line(x: Any) -> dict:
    """One good-at line as the shelf serves it: ``{text, section, anchor}``
    (a line stored as a plain string before M4a has no section)."""
    if isinstance(x, dict):
        return {"text": str(x.get("text") or ""), "section": x.get("section"),
                "anchor": x.get("anchor")}
    return {"text": str(x or ""), "section": None, "anchor": None}


def _report(d, artifact_id: str) -> Optional[dict]:
    r = d.fetchone("SELECT id, kind, title, body, task_id FROM artifacts WHERE id = ?",
                   (str(artifact_id or ""),))
    return dict(r) if r else None


def _recipe(module: str, engine: str, d) -> Optional[dict]:
    """The model's Recipe in this Module: the live version, else the newest."""
    from okuro.ai_models import recipes as R

    try:
        return R.get(R.recipe_id_for(module, engine), db=d)
    except Exception as exc:  # noqa: BLE001 — no store: no Recipe
        log.debug("recipe of %s/%s unreadable: %s", module, engine, exc)
        return None


def _link_rows(d, recipe_ids: Iterable[str]) -> dict[str, dict]:
    """The newest link row per Recipe id: ``{recipe id: {report, title,
    good_at, at}}`` (``report`` None = unlinked)."""
    ids = sorted(set(recipe_ids))
    out: dict[str, dict] = {}
    if not ids:
        return out
    marks = ",".join("?" for _ in ids)
    for r in d.fetchall(f"SELECT recipe_id, decision, created_at FROM recipe_events "
                        f"WHERE kind = ? AND recipe_id IN ({marks}) ORDER BY id",
                        (LINK_KIND, *ids)):
        dec = _loads(r["decision"], {})
        out[r["recipe_id"]] = {"report": dec.get("report"), "title": dec.get("title"),
                               "good_at": list(dec.get("good_at") or []),
                               "at": r["created_at"]}
    reports = sorted({v["report"] for v in out.values() if v["report"]})
    tasks: dict = {}
    if reports:
        marks = ",".join("?" for _ in reports)
        tasks = {r["id"]: r["task_id"] for r in d.fetchall(
            f"SELECT id, task_id FROM artifacts WHERE id IN ({marks})", tuple(reports))}
    for v in out.values():
        v["href"] = _href(v["report"], tasks.get(v["report"]))
    return out


def found_reports(recipe_id: str, *, db=None) -> list[dict]:
    """The research reports the RECORDS point at for this Recipe, newest
    first: ``[{report, title}]`` — the reports titled like an onboarding's
    research (``onboarding_binding.RESEARCH_TITLE``) of every task whose gate
    decided a version of it (``recipe_events.decision_ref`` ``gate:<task>/…``).
    A pointer for the owner's link, never a link by itself."""
    from okuro.orchestrator.onboarding_binding import RESEARCH_TITLE

    d = _db(db)
    try:
        refs = d.fetchall("SELECT DISTINCT decision_ref FROM recipe_events "
                          "WHERE recipe_id = ? AND decision_ref LIKE 'gate:%'", (recipe_id,))
        tasks = sorted({str(r["decision_ref"])[5:].split("/", 1)[0] for r in refs} - {""})
        if not tasks:
            return []
        marks = ",".join("?" for _ in tasks)
        rows = d.fetchall(f"SELECT id, title FROM artifacts WHERE kind = 'report' "
                          f"AND task_id IN ({marks}) AND title LIKE ? "
                          f"ORDER BY created_at DESC, id", (*tasks, f"{RESEARCH_TITLE}%"))
    except Exception as exc:  # noqa: BLE001 — no records: nothing found
        log.debug("research reports of %s unreadable: %s", recipe_id, exc)
        return []
    return [{"report": r["id"], "title": r["title"]} for r in rows]


def _good_at(link: Optional[dict], found: list[dict], has_recipe: bool) -> dict:
    """``{lines: [{text, section, anchor}], report, title, href, linked_at,
    says, found}`` — ``says`` is the sentence shown instead of lines (None
    when there are lines)."""
    if link and link.get("report"):
        lines = [_line(x) for x in link.get("good_at") or []]
        return {"lines": lines, "report": link["report"], "title": link.get("title"),
                "href": link.get("href"), "linked_at": link.get("at"),
                "says": None if lines else NO_LINES,
                "found": [f for f in found if f["report"] != link["report"]]}
    return {"lines": [], "report": None, "title": None, "href": None, "linked_at": None,
            "says": NO_LINES if (has_recipe and found) else NOT_RESEARCHED,
            "found": found if has_recipe else []}


def research_of(module: str, engine: str, *, db=None) -> dict:
    """What the shelf says the model is good at (:func:`_good_at`)."""
    from okuro.ai_models import recipes as R

    d = _db(db)
    rid = R.recipe_id_for(module, engine)
    rec = _recipe(module, engine, d)
    link = _link_rows(d, [rid]).get(rid) if rec else None
    return _good_at(link, found_reports(rid, db=d) if rec else [], rec is not None)


def link_research(module: str, engine: str, report: str, good_at: list, *,
                  decision_ref: str, actor: str = "", surface: str = "api", db=None) -> dict:
    """Link the model's Recipe in ``module`` to its research ``report`` with
    the good-at lines taken from it — THE writer of the link. A line is a
    string or ``{text, section, anchor}``; it is stored as ``{text, section,
    anchor}`` where section and anchor are where the text stands in the
    report (``report_quotes.place``; a given anchor picks among repeats).
    Refused: no Recipe, no such report, a line the report does not say
    (ignoring case, spacing and markdown marks), more than
    :data:`GOOD_AT_MAX` lines or a line over :data:`LINE_MAX`. One
    ``recipe_events`` row; the newest wins. Returns :func:`research_of`."""
    from okuro.ai_models.report_quotes import place

    d = _db(db)
    rec = _recipe(module, engine, d)
    if rec is None:
        raise _refused(f"{engine!r} has no Recipe in {module!r}; a research report links "
                       f"to a Recipe")
    rep = _report(d, report)
    if rep is None or rep.get("kind") != "report":
        raise _refused(f"there is no report {report!r}")
    if not isinstance(good_at, list):
        raise _refused("good_at is a list of lines taken from the report")
    given = [(_line(x)["text"].strip(), _line(x)["anchor"]) for x in good_at]
    given = [(text, anchor) for text, anchor in given if text]
    lines = [text for text, _ in given]
    if len(lines) > GOOD_AT_MAX:
        raise _refused(f"a link holds at most {GOOD_AT_MAX} good-at lines")
    text_of_report = rep.get("body") or ""
    body = _plain(text_of_report)
    for line in lines:
        if len(line) > LINE_MAX:
            raise _refused(f"a good-at line is at most {LINE_MAX} characters ({line[:60]!r})")
        if _plain(line) not in body:
            raise _refused(f"the report does not say {line!r}")
    if len(set(lines)) != len(lines):
        raise _refused("each good-at line is given once")
    stored = [{"text": text, **place(text_of_report, text, anchor=anchor)}
              for text, anchor in given]
    with d.transaction():
        d.execute("INSERT INTO recipe_events (recipe_id, version, kind, decision_ref, actor, "
                  "surface, decision) VALUES (?, ?, ?, ?, ?, ?, ?)",
                  (rec["id"], int(rec["version"]), LINK_KIND, decision_ref, actor or surface,
                   surface, json.dumps({"report": rep["id"], "title": rep.get("title"),
                                        "good_at": stored})))
    return research_of(module, engine, db=d)


def unlink_research(module: str, engine: str, *, decision_ref: str, actor: str = "",
                    surface: str = "api", db=None) -> dict:
    """No report linked any more (one row; the lines go with it)."""
    d = _db(db)
    rec = _recipe(module, engine, d)
    if rec is None:
        raise _refused(f"{engine!r} has no Recipe in {module!r}")
    with d.transaction():
        d.execute("INSERT INTO recipe_events (recipe_id, version, kind, decision_ref, actor, "
                  "surface, decision) VALUES (?, ?, ?, ?, ?, ?, ?)",
                  (rec["id"], int(rec["version"]), LINK_KIND, decision_ref, actor or surface,
                   surface, json.dumps({"report": None, "good_at": []})))
    return research_of(module, engine, db=d)


# --- quoted good-at lines (model shelf M4a) ---------------------------------------------

def _source_report(module: str, engine: str, d) -> Optional[dict]:
    """THE report a model's good-at lines are quoted from: the one linked to
    its Recipe, else the newest the records point at (:func:`found_reports`).
    None: no Recipe, or no report — the model is not researched yet."""
    from okuro.ai_models import recipes as R

    if _recipe(module, engine, d) is None:
        return None
    rid = R.recipe_id_for(module, engine)
    link = _link_rows(d, [rid]).get(rid) or {}
    for report in [link.get("report"), *(f["report"] for f in found_reports(rid, db=d))]:
        row = _report(d, report) if report else None
        if row is not None and row.get("kind") == "report":
            return row
    return None


def good_at_candidates(module: str, engine: str, *, db=None) -> dict:
    """The good-at lines okuro OFFERS for one model, quoted from its report
    (:func:`_source_report`): ``{module, model, report, title, href,
    candidates: [{text, section, anchor}], says}``. Each candidate is an
    exact substring of the report's text (``report_quotes.candidates``: the
    sentences naming a strength, else every sentence). ``says`` is
    :data:`NOT_RESEARCHED` only when there is no report; :data:`NO_QUOTES`
    when the report holds no sentence; else None. No language model."""
    from okuro.ai_models.report_quotes import candidates

    d = _db(db)
    row = _source_report(module, engine, d)
    if row is None:
        return {"module": module, "model": engine, "report": None, "title": None,
                "href": None, "candidates": [], "says": NOT_RESEARCHED}
    found = candidates(row.get("body") or "")
    return {"module": module, "model": engine, "report": row["id"], "title": row.get("title"),
            "href": _href(row["id"], row.get("task_id")), "candidates": found,
            "says": None if found else NO_QUOTES}


def _good_at_answer(module: str, engine: str, good_at: dict) -> dict:
    return {"module": module, "model": engine, **good_at}


def confirm_good_at(module: str, engine: str, lines: list, *, decision_ref: str,
                    actor: str = "", surface: str = "api", db=None) -> dict:
    """The owner confirms (or trims) quoted lines: the model's Recipe is
    linked to its report (:func:`_source_report`) with ``lines`` through
    :func:`link_research`, which refuses a line the report does not say.
    Refused when the model has no report. Returns ``{module, model,
    ...good_at}``."""
    d = _db(db)
    row = _source_report(module, engine, d)
    if row is None:
        raise _refused(f"{engine!r} in {module!r} is {NOT_RESEARCHED}: there is no research "
                       f"report to quote from")
    got = link_research(module, engine, row["id"], list(lines or []), decision_ref=decision_ref,
                        actor=actor, surface=surface, db=d)
    return _good_at_answer(module, engine, got)


def remove_good_at(module: str, engine: str, *, decision_ref: str, actor: str = "",
                   surface: str = "api", db=None) -> dict:
    """The owner removes the model's good-at lines (the link goes with them:
    :func:`unlink_research`). Returns ``{module, model, ...good_at}``."""
    got = unlink_research(module, engine, decision_ref=decision_ref, actor=actor,
                          surface=surface, db=db)
    return _good_at_answer(module, engine, got)


# --- speed: THE ask-first reader --------------------------------------------------------

def speed_of(module: str, engine: str, *, amap: dict, db=None) -> dict:
    """``{quality: {seconds, source, runs, basis}}`` for one picture / clip /
    piece from the ONE reader the Prompt Sets proposal and its model chips
    use (``prompt_sets.propose.estimate``): the live Recipe version's own
    measured runs once it has three, else the model's (``MakeSide.model_time``
    -> ``make.estimate``), else unknown (:data:`SPEED_UNKNOWN`). A Module whose
    time grows with the words has no time without words: unknown."""
    from okuro.ai_models import recipes as R
    from okuro.media.prompt_sets import propose as P

    d = _db(db)
    side = P.MakeSide(amap)
    try:
        live = R.recipe_for(module, None, engine, db=d)
    except Exception:  # noqa: BLE001
        live = None
    out = {}
    for q in QUALITIES:
        try:
            est = P.estimate(1, recipe=live, quality=q, db=d, unknown=SPEED_UNKNOWN,
                             model_time=lambda q=q: side.model_time(module, q, engine, [""]))
        except Exception as exc:  # noqa: BLE001 — an unreadable time is unknown
            log.debug("speed of %s/%s unreadable: %s", module, engine, exc)
            est = {"seconds": None, "source": None, "runs": None, "basis": SPEED_UNKNOWN}
        out[q] = {k: est.get(k) for k in ("seconds", "source", "runs", "basis")}
    return out


# --- the owner's verdicts: thumbs + compare picks ----------------------------------------

def verdicts(module: Optional[str] = None, *, db=None) -> list[dict]:
    """Every Made result the owner rated or picked, in one read (``module``
    None = every Module): ``[{id, module, engine, kind, rating, rated_at,
    picks: [{group, at}]}]`` — ``engine`` is the model that made it, from THE
    one reader (``make.model_of``), the Module from the result's recipe, the
    kind from its pick record, ``picks`` its owner picks, one per compare
    group (``better.COMPARE_PICKS``). A result naming no model is left out:
    there is no model to credit."""
    from okuro.media.made import _NOT_TEST
    from okuro.media.make import model_of

    d = _results(db)
    where = ("(json_extract(a.meta, '$.rating') IN (1, -1) OR j.key IS NOT NULL) "
             f"AND {_NOT_TEST}")
    args: tuple = ()
    if module:
        where += " AND json_extract(a.meta, '$.recipe.ability') = ?"
        args = (module,)
    try:
        rows = d.fetchall(
            "SELECT a.id, a.meta, json_extract(j.value, '$.group') AS grp, "
            "json_extract(j.value, '$.at') AS picked_at FROM assets a "
            "LEFT JOIN json_each(a.meta, '$.compare_picks') j "
            f"WHERE {where} ORDER BY a.created_at, a.rowid, j.key", args)
    except Exception as exc:  # noqa: BLE001 — no store: no verdicts
        log.debug("verdicts unreadable: %s", exc)
        return []
    out: dict[str, dict] = {}
    for r in rows:
        v = out.get(r["id"])
        if v is None:
            meta = _loads(r["meta"], {})
            pick = (meta.get("run") or {}).get("pick")
            rating = meta.get("rating")
            v = out[r["id"]] = {
                "id": r["id"], "module": (meta.get("recipe") or {}).get("ability"),
                "engine": model_of({"meta": meta}),
                "kind": (pick.get("kind") if isinstance(pick, dict) else None) or None,
                "rating": int(rating) if rating in (1, -1) else None,
                "rated_at": meta.get("rated_at"), "picks": []}
        if r["grp"]:
            v["picks"].append({"group": r["grp"], "at": r["picked_at"]})
    return [v for v in out.values() if v["engine"]]


def _members(groups: Iterable[str], d) -> dict[str, set]:
    """``{group: {model}}`` — the model (``make.model_of``) of every member of
    each compare group as Made shows the group (``made._member``: made in it,
    or joined it — the original of "Try other models"). The query only
    narrows the rows the way ``made.compare_group`` does; ``_member`` decides."""
    from okuro.media.made import _member
    from okuro.media.make import model_of

    gs = sorted({str(g) for g in groups if g})
    out: dict[str, set] = {g: set() for g in gs}
    for i in range(0, len(gs), 400):
        chunk = gs[i:i + 400]
        marks = ",".join("?" for _ in chunk)
        for r in d.fetchall(
                f"SELECT a.meta FROM assets a WHERE json_extract(a.meta, '$.run.compare.group') "
                f"IN ({marks}) OR EXISTS (SELECT 1 FROM json_each(a.meta, '$.compare_in') j "
                f"WHERE json_extract(j.value, '$.group') IN ({marks}))", (*chunk, *chunk)):
            meta = _loads(r["meta"], {})
            model = model_of({"meta": meta})
            if model:
                for g in chunk:
                    if _member(meta, g) is not None:
                        out[g].add(model)
    return out


def compares(rows: list[dict], *, db=None) -> list[dict]:
    """The compare groups the owner picked in, newest pick first: ``{group,
    winner, kind (the picked result's), at, asset, models (the model of every
    member of the group — :func:`_members`)}``."""
    picked = [(r, p) for r in rows for p in r.get("picks") or []]
    if not picked:
        return []
    try:
        members = _members((p["group"] for _, p in picked), _results(db))
    except Exception as exc:  # noqa: BLE001 — the pick still names its winner
        log.debug("compare members unreadable: %s", exc)
        members = {}
    out = [{"group": p["group"], "winner": r["engine"], "kind": r["kind"],
            "at": p["at"], "asset": r["id"],
            "models": sorted(members.get(p["group"]) or {r["engine"]})} for r, p in picked]
    out.sort(key=lambda c: (str(c["at"] or ""), c["group"]), reverse=True)
    return out


def _kind_rows(counts: dict, names: dict[str, str], order: list[str]) -> list[dict]:
    """Rows in the Module's kind order, then kinds no longer listed, then
    the results that recorded no kind."""
    def rank(k):
        if k is None:
            return (2, "")
        return (0, order.index(k)) if k in order else (1, str(k))

    return [{"kind": k, "name": KIND_NOT_RECORDED if k is None else names.get(k, k), **v}
            for k, v in sorted(counts.items(), key=lambda kv: rank(kv[0]))]


def ratings_by_kind(rows: list[dict], engine: str, names: dict[str, str],
                    order: list[str]) -> list[dict]:
    """The owner's thumbs on this model's results: ``[{kind, name, up,
    down}]`` (only kinds with a thumb)."""
    counts: dict = {}
    for r in rows:
        if r["engine"] != engine or r["rating"] is None:
            continue
        c = counts.setdefault(r["kind"], {"up": 0, "down": 0})
        c["up" if r["rating"] > 0 else "down"] += 1
    return _kind_rows(counts, names, order)


def wins_by_kind(rows: list[dict], engine: str, names: dict[str, str],
                 order: list[str]) -> list[dict]:
    """This model's wins — owner actions only: ``[{kind, name, wins, thumbs,
    compares, sources: [{source: thumb | compare, asset, group?, at}]}]``."""
    counts: dict = {}
    for r in rows:
        if r["engine"] != engine:
            continue
        if r["rating"] == 1:
            c = counts.setdefault(r["kind"], {"wins": 0, "thumbs": 0, "compares": 0,
                                              "sources": []})
            c["wins"] += 1
            c["thumbs"] += 1
            c["sources"].append({"source": THUMB, "asset": r["id"], "at": r["rated_at"]})
        for p in r.get("picks") or []:
            c = counts.setdefault(r["kind"], {"wins": 0, "thumbs": 0, "compares": 0,
                                              "sources": []})
            c["wins"] += 1
            c["compares"] += 1
            c["sources"].append({"source": COMPARE, "asset": r["id"], "group": p["group"],
                                 "at": p["at"]})
    return _kind_rows(counts, names, order)


def _results_by_model(module: str, limit: int, d) -> dict[str, list[str]]:
    """``{model: [ids of its newest Made results in this Module]}``, at most
    ``limit`` each (Made's own filters and order), the model from THE one
    reader (``make.model_of``) — one read for every model of the Module."""
    from okuro.media.made import _MADE, _NOT_TEST
    from okuro.media.make import model_of

    out: dict[str, list[str]] = {}
    try:
        rows = d.fetchall(
            f"SELECT a.id, a.meta FROM assets a WHERE {_MADE} AND {_NOT_TEST} "
            "AND json_extract(a.meta, '$.recipe.ability') = ? "
            "ORDER BY COALESCE(json_extract(a.meta, '$.recipe.made_at'), "
            "json_extract(a.meta, '$.file_mtime'), a.created_at) DESC, a.rowid DESC",
            (module,))
    except Exception as exc:  # noqa: BLE001
        log.debug("last results of %s unreadable: %s", module, exc)
        return out
    for r in rows:
        model = model_of({"meta": _loads(r["meta"], {})})
        if model and len(out.setdefault(model, [])) < limit:
            out[model].append(r["id"])
    return out


def last_results(module: str, engine: str, *, limit: int = LAST_RESULTS, db=None) -> list[str]:
    """The ids of the newest Made results this model made in this Module
    (Made's own filters and order; the model as ``make.model_of`` reads it)."""
    return _results_by_model(module, int(limit), _results(db)).get(engine, [])


# --- the code-safety verdict (ai_models.safety) ----------------------------------------

#: worst last — the level a model carries when several units disagree
_SAFETY_RANK = {"clean": 0, "flagged": 1, "quarantined": 2}


def _safety_summary(verdict: Any) -> Optional[dict]:
    """The compact code-safety verdict the shelf serves: ``{level, reasons,
    pickle_files, scanner, scanned_at}`` — never the per-file ``findings``
    (too large for a card). None when nothing was scanned."""
    if not isinstance(verdict, dict) or not verdict.get("level"):
        return None
    return {"level": verdict.get("level"),
            "reasons": list(verdict.get("reasons") or []),
            "pickle_files": list(verdict.get("pickle_files") or []),
            "scanner": verdict.get("scanner"),
            "scanned_at": verdict.get("scanned_at")}


def _safety(engines: list[dict], d) -> dict[str, Optional[dict]]:
    """``{engine id: its code-safety verdict}`` — the pre-adopt scan
    (:mod:`ai_models.safety`) stored on ``model_units.safety`` for the
    engine's bundle unit (``bundles:<id>``), compacted by :func:`_safety_summary`.
    None for an engine whose unit was not scanned yet (a model pulled before
    the scan shipped; a backfill fills it). Read in one query per 400
    engines."""
    ids = [str(e.get("id")) for e in engines if e.get("id")]
    out: dict[str, Optional[dict]] = {}
    for i in range(0, len(ids), 400):
        chunk = ids[i:i + 400]
        marks = ",".join("?" for _ in chunk)
        try:
            rows = d.fetchall(f"SELECT unit_id, safety FROM model_units "
                              f"WHERE unit_id IN ({marks})",
                              tuple(f"bundles:{x}" for x in chunk))
        except Exception as exc:  # noqa: BLE001 — no store / no column: no safety
            log.debug("unit safety unreadable: %s", exc)
            return out
        for r in rows:
            uid = str(r["unit_id"])
            eid = uid.split(":", 1)[1] if ":" in uid else uid
            out[eid] = _safety_summary(_loads(r["safety"], None))
    return out


# --- one Module's facts; every model across Modules ----------------------------------

def _row(amap: dict, module_id: str) -> Optional[dict]:
    return next((a for a in amap.get("abilities") or [] if a.get("id") == module_id), None)


def _engines(row: dict) -> list[dict]:
    return [e for e in (row.get("details") or {}).get("engines") or []
            if e.get("status") not in _GONE]


def _kinds(module_id: str, d) -> list[dict]:
    from okuro.ai_models import model_shelf as S

    try:
        return S.kinds_of(module_id, db=d)["kinds"]
    except S.ShelfRefused:
        return []


def _name_of(e: dict) -> str:
    """THE name a listed model is shown by (model_names.name_of) — never a raw id."""
    from okuro.ai_models.model_names import name_of

    return name_of(e)


def _facts(module_id: str, e: dict, *, amap: dict, kinds: list[dict], rows: list[dict],
           links: dict, benched: set, results: dict[str, list[str]], safety: dict, d) -> dict:
    from okuro.ai_models import recipes as R

    engine = e["id"]
    names = {k["id"]: k["name"] for k in kinds}
    order = [k["id"] for k in kinds]
    rec = _recipe(module_id, engine, d)
    rid = R.recipe_id_for(module_id, engine)
    return {
        "model": engine, "name": _name_of(e), "status": e.get("status"),
        "own": bool(e.get("own")),
        "safety": safety.get(engine),
        "recipe": ({"id": rec["id"], "version": rec["version"], "status": rec["status"]}
                   if rec else None),
        "good_at": _good_at(links.get(rid), found_reports(rid, db=d) if rec else [],
                            rec is not None),
        "weaknesses": list((rec or {}).get("weaknesses") or []),
        "ratings_by_kind": ratings_by_kind(rows, engine, names, order),
        "speed": speed_of(module_id, engine, amap=amap, db=d),
        "last_results": results.get(engine, []),
        "benched": engine in benched,
        "favourite_for": [k["id"] for k in kinds if k.get("favourite") == engine],
        "wins_by_kind": wins_by_kind(rows, engine, names, order),
    }


def module_facts(module_id: str, *, amap: dict, last: int = LAST_RESULTS, db=None) -> dict:
    """``{module, name, kinds: [{id, name, favourite}], models: [facts]}`` —
    one record per installed model of the Module (:func:`_facts`). Raises
    ``KeyError`` for a Module the map does not list."""
    from okuro.ai_models import model_shelf as S
    from okuro.ai_models import recipes as R

    d = _db(db)
    row = _row(amap, module_id)
    if row is None:
        raise KeyError(module_id)
    engines = _engines(row)
    kinds = _kinds(module_id, d)
    rows = verdicts(module_id, db=d)
    links = _link_rows(d, [R.recipe_id_for(module_id, e["id"]) for e in engines])
    benched = S.benched_ids(module_id, db=d)
    results = _results_by_model(module_id, max(1, min(int(last), LAST_MAX)), _results(d))
    safety = _safety(engines, d)
    return {"module": module_id, "name": row.get("name") or module_id,
            "kinds": [{"id": k["id"], "name": k["name"], "favourite": k.get("favourite")}
                      for k in kinds],
            "models": [_facts(module_id, e, amap=amap, kinds=kinds, rows=rows, links=links,
                              benched=benched, results=results, safety=safety, d=d)
                       for e in engines]}


def models(*, amap: dict, last: int = LAST_RESULTS, db=None) -> dict:
    """Every installed model across the Modules (the Models page): ``{models:
    [{model, name, modules: [{module, module_name, ...the Module's facts of
    it}]}]}``, models in name order, each Module in the map's order."""
    d = _db(db)
    by: dict[str, dict] = {}
    for a in amap.get("abilities") or []:
        if not _engines(a):
            continue
        got = module_facts(a["id"], amap=amap, last=last, db=d)
        for f in got["models"]:
            m = by.setdefault(f["model"], {"model": f["model"], "name": f["name"],
                                           "modules": []})
            m["modules"].append({"module": got["module"], "module_name": got["name"],
                                 **{k: v for k, v in f.items() if k not in ("model", "name")}})
    return {"models": sorted(by.values(), key=lambda m: (str(m["name"]).lower(), m["model"]))}


# --- the favourite nudge (owner decision d4d2e134 (3)) ---------------------------------

def _dismissed(module_id: str, d) -> dict[tuple, str]:
    """``{(kind, model): until}`` of every dismiss still holding."""
    now = _now()
    out: dict[tuple, str] = {}
    try:
        rows = d.fetchall("SELECT decision FROM recipe_events WHERE recipe_id = ? AND kind = ? "
                          "ORDER BY id", (f"module:{module_id}", DISMISS_KIND))
    except Exception as exc:  # noqa: BLE001
        log.debug("dismissed nudges of %s unreadable: %s", module_id, exc)
        return out
    for r in rows:
        dec = _loads(r["decision"], {})
        key = (dec.get("kind"), dec.get("model"))
        until = _parse(dec.get("until"))
        if until is not None and until > now:
            out[key] = dec["until"]
        else:
            out.pop(key, None)
    return out


def nudges(module_id: str, *, amap: dict, db=None) -> dict:
    """``{module, rule, nudges: [{module, kind, kind_name, model, name,
    favourite, wins, of, groups, says, accept, dismiss}]}`` — per kind, the
    owner's last :data:`NUDGE_RULE` ``of`` compare picks (only those the
    kind's favourite took part in, when it has one); a model with at least
    ``wins`` of them that is not the favourite, is Ready in the Module, not
    benched for it and not dismissed is suggested. ``accept`` is the call
    that makes it the favourite (the owner's); nothing here sets one."""
    from okuro.ai_models import model_shelf as S

    d = _db(db)
    row = _row(amap, module_id)
    if row is None:
        raise KeyError(module_id)
    ready = {e["id"]: e for e in _engines(row) if e.get("status") == "ready"}
    benched = S.benched_ids(module_id, db=d)
    dismissed = _dismissed(module_id, d)
    picks = compares(verdicts(module_id, db=d), db=d)
    out = []
    for k in _kinds(module_id, d):
        fav = k.get("favourite")
        window = [c for c in picks if c["kind"] == k["id"] and (not fav or fav in c["models"])]
        window = window[:NUDGE_RULE["of"]]
        for model, won in Counter(c["winner"] for c in window).most_common():
            if (won < NUDGE_RULE["wins"] or model == fav or model not in ready
                    or model in benched or (k["id"], model) in dismissed):
                continue
            name = ready[model].get("name") or model
            out.append({
                "module": module_id, "kind": k["id"], "kind_name": k["name"],
                "model": model, "name": name, "favourite": fav, "wins": won,
                "of": len(window),
                "groups": [c["group"] for c in window if c["winner"] == model],
                "says": NUDGE_SAYS.format(model=name, wins=won, of=len(window), kind=k["name"]),
                "accept": {"method": "PUT",
                           "path": f"/api/model-shelf/modules/{module_id}/favourites/{k['id']}",
                           "body": {"engine": model}},
                "dismiss": {"method": "POST",
                            "path": f"/api/model-shelf/modules/{module_id}/nudges/dismiss",
                            "body": {"kind": k["id"], "model": model}},
            })
    return {"module": module_id, "rule": dict(NUDGE_RULE), "nudges": out}


def dismiss_nudge(module_id: str, kind: str, model: str, *, decision_ref: str,
                  actor: str = "", surface: str = "api", db=None) -> dict:
    """The owner says "not now" to one nudge: it stays away
    ``NUDGE_RULE["dismiss_days"]`` days (one Module event row). Returns
    ``{module, kind, model, until}``."""
    from okuro.ai_models import model_shelf as S
    from okuro.ai_models.recipes import _module_event

    d = _db(db)
    if not str(kind or "").strip() or not str(model or "").strip():
        raise _refused("say which kind and which model")
    kinds = {k["id"] for k in S.kinds_of(module_id, db=d)["kinds"]}   # no such Module: refused
    if kind not in kinds:
        raise _refused(f"{kind!r} is not a kind of {module_id!r}")
    until = _iso(_now() + timedelta(days=int(NUDGE_RULE["dismiss_days"])))
    with d.transaction():
        _module_event(d, module_id, DISMISS_KIND, decision_ref, actor, surface,
                      {"kind": kind, "model": model, "until": until})
    return {"module": module_id, "kind": kind, "model": model, "until": until}


__all__ = ["COMPARE", "DISMISS_KIND", "GOOD_AT_MAX", "KIND_NOT_RECORDED", "LAST_MAX",
           "LAST_RESULTS", "LINE_MAX", "LINK_KIND", "NOT_RESEARCHED", "NO_LINES", "NO_QUOTES",
           "NUDGE_RULE", "NUDGE_SAYS", "REPORT_HREF", "SPEED_UNKNOWN", "THUMB", "compares",
           "confirm_good_at", "dismiss_nudge", "found_reports", "good_at_candidates",
           "last_results", "link_research", "models", "module_facts", "nudges",
           "ratings_by_kind", "remove_good_at", "research_of", "speed_of", "unlink_research",
           "verdicts", "wins_by_kind"]
