# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: ONE READINESS TRUTH for a Module (owner 2026-11-18: "I don't
#          understand what to hook where, what is active, what can be used. A
#          dummy user needs to be able to do this."). Every surface that shows a
#          Module — Make, Studio's palette and nodes, Abilities, Models — reads
#          the SAME object: is it usable, why not, in plain words, and the ONE
#          action that fixes it. Derived only from data: Make's own rule
#          (make.makes_now), the ability map's row (engines, GPU room,
#          downloads, discovery), the Recipe store (live and tested versions per
#          model, their per-mode proof) and the Module's modes. No Module id,
#          port name or model name is in this file (owner rule 2026-11-07:
#          Studio works with every model, no special cases).
# index:
#   STATES / SAYS / ACTION_LABELS
#   def go_choices      (module -> the tested versions the owner can make live now)
#   def proofs / proof_says (a version named by its test: date, runs, the owner's ratings)
#   def of              (one ability row -> {state, says, action[, news]})
#   def for_rows        (the rows of a map, with Make's rule and the choices)
# AGENT_HEADER_END -->
"""One readiness truth per Module: ``{state, says, action}``.

**States** — exactly one, decided in this order:

* ``ready`` — Make can start it now (``make.makes_now``: a ready engine, or
  the cloud picture route). No action. When a model was TESTED here for it
  since (a new model, or a newer version of one in use) and the store would
  make it live, the row also carries ``news``: ``{says, action}`` — plain
  words and the same ``go_live`` action, so a ready Module never hides a
  model that waits only for the owner's go (owner 2026-11-19).
* ``busy`` — something is under way: a download, a test, or a proven engine
  waiting for room on the graphics card. No action: it ends by itself.
* ``waiting_for_go`` — a model was TESTED here for this Module, but no version
  of it is live: it waits only for the owner's go. Action ``go_live``: the
  owner's own confirm (the existing owner route POST /api/recipes/{id}/live),
  listing the newest tested version per model that the store would accept
  (every declared mode proven — ``recipes.coverage``, the rule set_live
  enforces). Each choice is NAMED BY ITS TEST (owner, Studio prototype
  2026-11-19: no model name visible to a user): ``says`` = "Tested 16 Nov ·
  6 test runs passed · 66 results · liked 3 of 4", from its test runs and the owner's
  own ratings of its results (:func:`proofs`); the model and Recipe ids stay
  in the choice for an expert's Details fold only, never in ``says``.
* ``needs_model`` — nothing tested or installed runs it. Action
  ``find_model``: Discoveries for the Module's mode (paste a link, Try) —
  okuro downloads nothing of its own choice (owner rule D6); or
  ``open_ability`` when a model is already on this computer (untested,
  removed and can come back, or one whose test here FAILED — "Its model
  failed its test here", never "No model for this yet"): its details hold
  the way back.
* ``unavailable`` — this computer cannot (no strong enough graphics card,
  the licence does not cover the country, a cloud assistant does it). No
  action.

**Isolation.** Computed from what the CURRENT scope shows: the ability row is
the scope's own (hidden engines already off it), and a tested version of a
hidden model is never a choice outside a scope that shows hidden models
(``ai_models.hidden``) — in the normal scope nothing hints that one exists.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence

from okuro.ai_models.abilities import NOT_HERE_TEXT

log = logging.getLogger("okuro.ai_models.readiness")

READY, BUSY, WAITING_FOR_GO, NEEDS_MODEL, UNAVAILABLE = (
    "ready", "busy", "waiting_for_go", "needs_model", "unavailable")
STATES = (READY, BUSY, WAITING_FOR_GO, NEEDS_MODEL, UNAVAILABLE)

GO_LIVE, FIND_MODEL, OPEN_ABILITY = "go_live", "find_model", "open_ability"
ACTIONS = (GO_LIVE, FIND_MODEL, OPEN_ABILITY)
ACTION_LABELS = {GO_LIVE: "Make it live…", FIND_MODEL: "Find a model…",
                 OPEN_ABILITY: "See its models"}

#: Every sentence ``says`` can be — plain words, never a model name. The
#: three "cannot here" reasons are the ability card's own words
#: (``abilities.NOT_HERE_TEXT``), filled in below so there is one source.
SAYS: dict[str, str] = {
    "ready": "Ready",
    "ready_cloud": "Ready · made in the cloud",
    "getting_ready": "Getting ready",
    "downloading": "Getting ready · downloading",
    "downloading_pct": "Getting ready · downloading {pct} %",
    "testing": "Getting ready · being tested",
    "waiting": "Waiting for the graphics card",
    "waiting_for_go": "Tested here · waiting for your go",
    "news": "A tested model is waiting for your go",
    "no_model": "No model for this yet",
    # a model IS on this computer for it, but its test here failed (Faster Whisper:
    # "libcublas.so.12 is not found") — not "no model": its details hold why
    "failed": "Its model failed its test here",
    "reonboard": "Its model needs to be added again",
    "on_disk": "A model is here · not tested yet",
    "again": "A model you removed can come back",
    "not_made_here": "okuro cannot make this here yet",
}
#: ability-map reasons that mean "this computer cannot" (no action fixes it here)
_CANNOT = ("needs_stronger_gpu", "licence_territory", "uses_cloud")
SAYS.update({r: NOT_HERE_TEXT[r] for r in _CANNOT})


# --- the go-live choices -------------------------------------------------------------

#: (recipe_id, version) -> (signature, complete, at). Coverage is a function of
#: the immutable version and its test runs; the signature is every run's
#: (id, mode, graph sha256, proof, verdict) — what an added run or an in-place
#: re-proof (recipes.reproof_runs) changes. The TTL is only a backstop for a
#: Made item a proof points at being deleted. Measured 2026-11-19: one
#: coverage read ~0.08 s, every Module's candidates ~2.4 s cold, ~0.09 s warm —
#: GET /api/make is polled every 2.5 s while a job runs.
_COVERED: dict[tuple[str, int], tuple[Any, bool, float]] = {}
COVERAGE_TTL_S = 3600.0


def _complete(rid: str, version: int, sig: Any, *, db=None,
              clock: Callable[[], float] = time.monotonic) -> bool:
    """Would set_live accept this version — every declared mode proven?"""
    key = (rid, int(version))
    hit = _COVERED.get(key)
    now = clock()
    if hit is not None and hit[0] == sig and now - hit[2] < COVERAGE_TTL_S:
        return hit[1]
    from okuro.ai_models import recipes as R

    try:
        ok = not R.coverage(rid, int(version), db=db)["missing"]
    except Exception as exc:  # noqa: BLE001 — an unreadable proof is no proof
        log.debug("coverage of %s v%s unreadable: %s", rid, version, exc)
        ok = False
    _COVERED[key] = (sig, ok, now)
    return ok


def _run_signatures(rids: Iterable[str], *, db=None) -> dict[tuple[str, int], Any]:
    ids = sorted(set(rids))
    if not ids:
        return {}
    from okuro.ai_models import recipes as R

    try:
        rows = R._db(db).fetchall(
            "SELECT recipe_id, version, id, mode, graph_sha256, proof, verdict "
            f"FROM recipe_test_runs WHERE recipe_id IN ({', '.join('?' for _ in ids)})",
            tuple(ids))
    except Exception as exc:  # noqa: BLE001 — no run store: every version unproven
        log.debug("test runs unreadable: %s", exc)
        return {}
    out: dict[tuple[str, int], list] = {}
    for r in rows:
        out.setdefault((r["recipe_id"], int(r["version"])), []).append(
            (str(r["id"]), r["mode"], r["graph_sha256"], r["proof"], r["verdict"]))
    return {k: tuple(sorted(v, key=lambda x: tuple(str(p) for p in x))) for k, v in out.items()}


#: (scope, refs) -> ((hidden refs, refs with a bundle), at). The check reads
#: bundles and the discovery store (~0.2 s for 40 models, measured
#: 2026-11-19); a model's tags and files change rarely, so the poll of
#: GET /api/make reads it once a minute.
_VIEW: dict[tuple[str, bool, tuple[str, ...]], tuple[tuple[set, set], float]] = {}
VIEW_TTL_S = 60.0
#: engine states (ability map) that make a model's go-live pointless here
_GONE = ("removed", "not_licensed_here")


def _scope_view(refs: Iterable[str]) -> tuple[set[str], set[str]]:
    """``(hidden, bundled)`` among ``refs``: the models no view of the current
    scope may show (``ai_models.hidden``; none inside a scope that shows
    them), and the ones whose bundle is on this computer."""
    refs = sorted(set(refs))
    if not refs:
        return set(), set()
    from okuro.ai_models.hidden import hidden_engine_ids, shows_hidden
    from okuro.extensions.isolation import scope_name

    shows = shows_hidden()
    key = (scope_name(), shows, tuple(refs))
    hit = _VIEW.get(key)
    if hit is not None and time.monotonic() - hit[1] < VIEW_TTL_S:
        return set(hit[0][0]), set(hit[0][1])
    bundles = []
    try:
        from okuro.ai_models.bundle import bundles_root, load_bundle

        root = bundles_root()
        bundles = [b for b in (load_bundle(root / r) for r in refs) if b is not None]
    except Exception as exc:  # noqa: BLE001 — no bundle store: names and extensions decide
        log.debug("bundles unreadable for the scope check: %s", exc)
    off = set() if shows else hidden_engine_ids(
        bundles, [{"id": r, "name": r} for r in refs]) & set(refs)
    bundled = {b.id for b in bundles} & set(refs)
    _VIEW[key] = ((set(off), set(bundled)), time.monotonic())
    return off, bundled


def go_choices(modules: Optional[Iterable[str]] = None, *, db=None,
               shown: Optional[Mapping[str, str]] = None,
               hidden: Optional[Callable[[Iterable[str]], set]] = None,
               present: Optional[Callable[[Iterable[str]], set]] = None,
               complete: Optional[Callable[[str, int, Any], bool]] = None) -> dict[str, list[dict]]:
    """Module id -> the versions the owner can make live there NOW, one per
    model: the newest TESTED version newer than that model's live one, of a
    runner okuro still has, that the store would accept (every declared mode
    proven — the rule ``recipes.set_live`` enforces), of a model the current
    scope shows and that is ON THIS COMPUTER: its bundle is here, or the
    scope's ability map lists it (``shown``: engine id -> its state, e.g. a
    model a runtime serves), and the map does not call it removed or
    unlicensed here. Most recently tested first. ``modules`` limits the read.
    Each choice: ``{recipe, version, model, name, tested_at, live_version,
    says, proof}`` (``live_version``: the version of that model in use now,
    None for a model new to the Module; ``says``: the version named by its
    test, :func:`proof_says`) — model and Recipe names for an expert's
    Details fold only."""
    from okuro.ai_models import recipes as R
    from okuro.ai_models.model_names import humanize

    want = None if modules is None else set(modules)
    if want is not None and not want:
        return {}
    try:
        # the columns this needs, not the versions' graphs (read on every poll)
        rows = [dict(r) for r in R._db(db).fetchall(
            "SELECT id, module, model_ref, version, status, runner, tested_at FROM recipes "
            "WHERE status IN (?, ?)", (R.TESTED, R.LIVE))]
    except Exception as exc:  # noqa: BLE001 — no store: nothing to make live
        log.debug("recipes unreadable: %s", exc)
        return {}
    if want is not None:
        rows = [r for r in rows if r.get("module") in want]
    live = {(r["module"], r["model_ref"]): int(r["version"]) for r in rows
            if r.get("status") == R.LIVE}
    tested: dict[tuple[str, str], list[dict]] = {}
    for r in rows:
        key = (r["module"], r["model_ref"])
        if (r.get("status") != R.TESTED or R.is_removed_runner(r.get("runner"))
                or int(r["version"]) <= live.get(key, 0)):
            continue
        tested.setdefault(key, []).append(r)
    if not tested:
        return {}
    refs = {ref for _, ref in tested}
    view = _scope_view(refs) if (hidden is None or present is None) else (set(), set())
    off = hidden(refs) if hidden is not None else view[0]
    shown = dict(shown or {})
    here = (present(refs) if present is not None else view[1]) | set(shown)
    off |= {ref for ref in refs if ref not in here or shown.get(ref) in _GONE}
    sigs = _run_signatures({r["id"] for vs in tested.values() for r in vs}, db=db)
    ok = complete or (lambda rid, v, sig: _complete(rid, v, sig, db=db))
    out: dict[str, list[dict]] = {}
    for (module, ref), versions in tested.items():
        if ref in off:
            continue
        for r in sorted(versions, key=lambda x: -int(x["version"])):
            v = int(r["version"])
            if ok(r["id"], v, sigs.get((r["id"], v))):
                out.setdefault(module, []).append({
                    "recipe": r["id"], "version": v, "model": ref,
                    "name": humanize(ref) or ref, "tested_at": r.get("tested_at"),
                    "live_version": live.get((module, ref))})
                break
    for choices in out.values():
        choices.sort(key=lambda c: str(c.get("tested_at") or ""), reverse=True)
    try:
        # one read for every Module's choices; each confirm lists one Module
        pairs, stamps = _pairs(c for choices in out.values() for c in choices)
        got = proofs(pairs, db=db, tested_at=stamps or None)
        for choices in out.values():
            _named(choices, got)
    except Exception as exc:  # noqa: BLE001 — no proof read: the version and its date
        log.debug("choices could not be named by their test: %s", exc)
        for choices in out.values():
            for c in choices:
                c.setdefault("says", proof_says({"tested_at": c.get("tested_at")}, c["version"]))
    return out


# --- a version named by its test ------------------------------------------------------

#: (scope, recipe_id, version) -> (proof, at). Ratings change when the owner
#: rates a result, so a proof is read again after a minute; one read of the
#: asset store serves every version GET /api/make asks about.
_PROOF: dict[tuple[str, str, int], tuple[dict, float]] = {}
PROOF_TTL_S = 60.0


def _day(stamp: Any, *, now: Optional[float] = None) -> Optional[str]:
    """"16 Nov" for a stored UTC stamp ("2026-11-16 12:58:18"); the year is
    added when it is not this year's. None when there is no readable date."""
    import datetime as dt

    text = str(stamp or "").strip().replace("T", " ")[:19]
    try:
        d = dt.datetime.strptime(text[:10], "%Y-%m-%d")
    except ValueError:
        return None
    year = dt.datetime.fromtimestamp(now if now is not None else time.time(),
                                     dt.timezone.utc).year
    return f"{d.day} {d:%b}" + ("" if d.year == year else f" {d.year}")


def _criterion_names() -> dict[str, str]:
    try:
        from okuro.ai_models.judge_sheet import OVERALL, criteria

        names = {OVERALL["id"]: OVERALL["name"]}
        for crits in (criteria().get("kinds") or {}).values():
            names.update({c["id"]: c["name"] for c in crits})
        return names
    except Exception as exc:  # noqa: BLE001 — no sheet: criteria by their ids
        log.debug("judge criteria unreadable: %s", exc)
        return {}


def _judged_lines(stats: dict[str, dict]) -> tuple[list[str], list[str]]:
    """The judge sheet's own rule and words (ai_models.judge_sheet RULE,
    STRONG_SAYS, WEAK_SAYS) over one version's results: its strongest and
    weakest criteria, best evidence first."""
    from okuro.ai_models.judge_sheet import RULE, STRONG_SAYS, WEAK_SAYS

    names = _criterion_names()
    good, poor = [], []
    for cid, st in stats.items():
        n = st["n"]
        if n < RULE["min_judged"]:
            continue
        name = names.get(cid, cid)
        if st["good"] / n >= RULE["strong_share"]:
            good.append((-st["good"] / n, -n, STRONG_SAYS.format(name=name, k=st["good"], n=n)))
        if st["poor"] / n >= RULE["weak_share"]:
            poor.append((-st["poor"] / n, -n, WEAK_SAYS.format(name=name, k=st["poor"], n=n)))
    return [x[2] for x in sorted(good)], [x[2] for x in sorted(poor)]


def proofs(pairs: Iterable[tuple[str, int]], *, db=None, assets_db=None,
           tested_at: Optional[Mapping[tuple[str, int], Any]] = None) -> dict[tuple[str, int], dict]:
    """(recipe_id, version) -> what its test proved and how it looked:
    ``{tested_at, runs, passing, results, liked, disliked, strengths,
    weaknesses}``. ``runs`` / ``passing`` = its test runs and the ones that
    pass (``recipes.passing``, the rule coverage counts); ``results`` = the
    results made with it that this scope can read (``assets.store.
    readable_stores``: inside an isolation, its own and normal okuro's);
    ``liked`` / ``disliked`` =
    the owner's thumbs on them; ``strengths`` / ``weaknesses`` = the judge
    sheet's lines over the owner's taps (its own rule: 3 judged at least).
    Counted from records only — no number that no record holds."""
    from okuro.ai_models import recipes as R
    from okuro.extensions.isolation import scope_name

    want = sorted({(str(r), int(v)) for r, v in pairs})
    if not want:
        return {}
    scope, now = scope_name(), time.monotonic()
    out: dict[tuple[str, int], dict] = {}
    todo = []
    for key in want:
        hit = _PROOF.get((scope, *key))
        if hit is not None and now - hit[1] < PROOF_TTL_S:
            out[key] = dict(hit[0])
        else:
            todo.append(key)
    if not todo:
        return out
    rids = sorted({r for r, _ in todo})
    marks = ", ".join("?" for _ in rids)
    d = R._db(db)
    acc = {k: {"tested_at": None, "runs": 0, "passing": 0, "results": 0, "liked": 0,
               "disliked": 0, "strengths": [], "weaknesses": []} for k in todo}
    stats: dict[tuple[str, int], dict[str, dict]] = {k: {} for k in todo}
    try:
        stamps = dict(tested_at or {}) or {
            (r["id"], int(r["version"])): r["tested_at"] for r in d.fetchall(
                f"SELECT id, version, tested_at FROM recipes WHERE id IN ({marks})", tuple(rids))}
        for k in todo:
            acc[k]["tested_at"] = stamps.get(k)
        for r in d.fetchall("SELECT recipe_id, version, verdict, checks FROM recipe_test_runs "
                            f"WHERE recipe_id IN ({marks})", tuple(rids)):
            k = (r["recipe_id"], int(r["version"]))
            if k in acc:
                acc[k]["runs"] += 1
                acc[k]["passing"] += int(R.passing({"verdict": r["verdict"],
                                                    "checks": R._loads(r["checks"], {})}))
    except Exception as exc:  # noqa: BLE001 — no run store: nothing proven said
        log.debug("test runs unreadable for the proof: %s", exc)
    rows: list = []
    seen_ids: set = set()
    try:
        if assets_db is not None:
            stores = [assets_db]
        else:
            # the scope's own results first; inside an isolation, normal okuro's
            # too (it reads normal through — the tests of a model ran there)
            from okuro.assets import store

            stores = [st for st, _root in store.readable_stores()]
        for st in stores:
            for r in st.fetchall(
                    "SELECT id, json_extract(meta, '$.run.recipe_id') AS rid, "
                    "json_extract(meta, '$.run.recipe_version') AS v, "
                    "json_extract(meta, '$.rating') AS rating, "
                    "json_extract(meta, '$.judge.criteria') AS taps FROM assets "
                    f"WHERE json_extract(meta, '$.run.recipe_id') IN ({marks})", tuple(rids)):
                if r["id"] not in seen_ids:
                    seen_ids.add(r["id"])
                    rows.append(r)
    except Exception as exc:  # noqa: BLE001 — no asset store: no results said
        log.debug("results unreadable for the proof: %s", exc)
    for r in rows:
        try:
            k = (str(r["rid"]), int(r["v"]))
        except (TypeError, ValueError):
            continue
        if k not in acc:
            continue
        acc[k]["results"] += 1
        if r["rating"] in (1, -1):
            acc[k]["liked" if r["rating"] == 1 else "disliked"] += 1
        taps = R._loads(r["taps"], {})
        for cid, step in (taps.items() if isinstance(taps, dict) else []):
            if step in ("good", "ok", "poor"):
                st = stats[k].setdefault(cid, {"good": 0, "ok": 0, "poor": 0, "n": 0})
                st[step] += 1
                st["n"] += 1
    for k in todo:
        try:
            acc[k]["strengths"], acc[k]["weaknesses"] = _judged_lines(stats[k])
        except Exception as exc:  # noqa: BLE001 — no sheet rule: no judged lines
            log.debug("judged lines unavailable: %s", exc)
        _PROOF[(scope, *k)] = (dict(acc[k]), now)
        out[k] = acc[k]
    return out


def _n(k: int, noun: str) -> str:
    return f"{k} {noun}" + ("" if k == 1 else "s")


def proof_says(proof: Mapping, version: int, *, now: Optional[float] = None) -> str:
    """A version in the owner's words, named by its test, never by a model:
    "Tested 16 Nov · 6 test runs passed · 66 results · liked 3 of 4 · Faces:
    3 of 4 judged good"; with no test run recorded: "version 5 · tested 16 Nov"."""
    day = _day(proof.get("tested_at"), now=now)
    runs, passing = int(proof.get("runs") or 0), int(proof.get("passing") or 0)
    if not runs:
        return f"version {int(version)}" + (f" · tested {day}" if day else "")
    parts = [f"Tested {day}" if day else "Tested",
             _n(runs, "test run") + " passed" if passing == runs
             else f"{passing} of {_n(runs, 'test run')} passed"]
    if proof.get("results"):
        parts.append(_n(int(proof["results"]), "result"))
    thumbs = int(proof.get("liked") or 0) + int(proof.get("disliked") or 0)
    if thumbs:
        parts.append(f"liked {int(proof.get('liked') or 0)} of {thumbs}")
    parts += list(proof.get("strengths") or [])[:1] + list(proof.get("weaknesses") or [])[:1]
    return " · ".join(parts)


def _named(choices: list[dict], got: Mapping[tuple[str, int], dict]) -> list[dict]:
    """``says`` / ``proof`` on each choice (in place). Two that would read the
    same in one list also say their version; if that still reads the same,
    their place in the list ("option 2") — never a model's name."""
    for c in choices:
        p = got.get((c["recipe"], int(c["version"]))) or {"tested_at": c.get("tested_at")}
        c["proof"] = p
        c["says"] = proof_says(p, c["version"])

    def twins() -> dict[str, int]:
        seen: dict[str, int] = {}
        for c in choices:
            seen[c["says"]] = seen.get(c["says"], 0) + 1
        return seen

    seen = twins()
    for c in choices:
        if seen[c["says"]] > 1 and not c["says"].startswith("version "):
            c["says"] = f"{c['says']} · version {int(c['version'])}"
    seen = twins()
    for i, c in enumerate(choices, 1):
        if seen[c["says"]] > 1:
            c["says"] = f"{c['says']} · option {i}"
    return choices


def _pairs(choices: Iterable[dict]) -> tuple[list, dict]:
    choices = list(choices)
    return ([(c["recipe"], int(c["version"])) for c in choices],
            {(c["recipe"], int(c["version"])): c.get("tested_at") for c in choices
             if c.get("tested_at")})


def name_choices(choices: list[dict], *, db=None, assets_db=None) -> list[dict]:
    """Each choice of ONE confirm named by its test (``says``, ``proof``)."""
    pairs, stamps = _pairs(choices)
    return _named(choices, proofs(pairs, db=db, assets_db=assets_db, tested_at=stamps or None))


# --- one row -> one readiness ----------------------------------------------------------

def _action(kind: str, module: Optional[str], **extra) -> dict:
    return {"kind": kind, "label": ACTION_LABELS[kind], "module": module, **extra}


def _busy_says(row: Mapping) -> str:
    stage = row.get("stage")
    if stage == "downloading":
        p = row.get("progress")
        return (SAYS["downloading_pct"].format(pct=round(float(p) * 100))
                if p is not None else SAYS["downloading"])
    if stage in ("testing", "waiting"):
        return SAYS[stage]
    return SAYS["getting_ready"]


def of(row: Mapping, *, runnable: bool, cloud: bool = False,
       choices: Sequence[dict] = (), modes: Sequence[str] = ()) -> dict:
    """The readiness of one Module from its ability-map row (``state``,
    ``reason``, ``source``, ``stage``, ``progress``), Make's own verdict
    (``runnable`` / ``cloud``: ``make.makes_now``), its go-live ``choices``
    (:func:`go_choices`) and its ``modes`` (Discoveries opens on the first).
    A ready Module's choices are its ``news``; a Module that is not ready
    waits for them (``waiting_for_go``). Pure: the same inputs give the same
    answer for every Module."""
    from okuro.ai_models import abilities as A

    mid = row.get("id")
    state = row.get("state")

    def out(st: str, says: str, action: Optional[dict] = None) -> dict:
        return {"state": st, "says": says, "action": action}

    find = _action(FIND_MODEL, mid, mode=(list(modes) or [None])[0])
    if runnable:
        ready = out(READY, SAYS["ready_cloud" if cloud else "ready"])
        if choices:
            # ready, and a model tested here since waits only for the owner's go
            ready["news"] = {"says": SAYS["news"],
                             "action": _action(GO_LIVE, mid, choices=[dict(c) for c in choices])}
        return ready
    if state == A.GETTING_READY:
        return out(BUSY, _busy_says(row))
    if choices:
        return out(WAITING_FOR_GO, SAYS["waiting_for_go"],
                   _action(GO_LIVE, mid, choices=[dict(c) for c in choices]))
    if state == A.CAN_ADD:
        src = row.get("source")
        if src in ("on_disk", "again"):
            return out(NEEDS_MODEL, SAYS[src], _action(OPEN_ABILITY, mid))
        return out(NEEDS_MODEL, SAYS["no_model"], find)
    reason = row.get("reason")
    if reason in _CANNOT:
        return out(UNAVAILABLE, SAYS[reason])
    if reason == "reonboard":
        return out(NEEDS_MODEL, SAYS["reonboard"], find)
    if state == A.READY:
        # an engine is ready, yet Make cannot start this Module here
        return out(UNAVAILABLE, SAYS["not_made_here"])
    if any(e.get("status") == A.E_FAILED for e in (row.get("details") or {}).get("engines") or ()):
        # nothing runs it, but a model here does — its test failed: see it, not "find one"
        return out(NEEDS_MODEL, SAYS["failed"], _action(OPEN_ABILITY, mid))
    return out(NEEDS_MODEL, SAYS["no_model"], find)


def for_rows(rows: Iterable[Mapping], *, modules: Optional[Mapping[str, Mapping]] = None,
             makes: Optional[Callable[[str, Mapping], tuple[bool, bool]]] = None,
             choices: Optional[Callable[[Iterable[str]], dict]] = None) -> dict[str, dict]:
    """Ability id -> its readiness, for every row of an ability map, with
    Make's rule (``make.makes_now``) and the go-live choices read once for
    every Module (a ready one's are its news; a busy one shows none).
    ``modules`` = live Module rows by id (their modes); injectable parts for
    tests."""
    rows = [r for r in rows if r.get("id")]
    if makes is None:
        from okuro.media import make

        dm = make.data_modules()
        makes = lambda aid, row: make.makes_now(aid, dict(row), dm=dm)  # noqa: E731
    if modules is None:
        try:
            from okuro.ai_models import recipes as R

            modules = {m["id"]: m for m in R.list_modules(status=R.LIVE)}
        except Exception as exc:  # noqa: BLE001 — no store: no modes
            log.debug("module rows unavailable: %s", exc)
            modules = {}
    verdict = {r["id"]: makes(r["id"], r) for r in rows}
    # every engine this scope's map lists, with its state (a model a runtime
    # serves has no bundle; a removed one may still have files)
    shown: dict[str, str] = {}
    for r in rows:
        for e in (r.get("details") or {}).get("engines") or []:
            if e.get("id") and shown.get(e["id"]) not in _GONE:
                shown[e["id"]] = str(e.get("status") or "")
    ids = [r["id"] for r in rows]
    picks = (choices(ids) if choices else go_choices(ids, shown=shown)) if rows else {}
    return {r["id"]: of(r, runnable=verdict[r["id"]][0], cloud=verdict[r["id"]][1],
                        choices=picks.get(r["id"]) or (),
                        modes=(modules.get(r["id"]) or {}).get("modes") or ())
            for r in rows}


__all__ = ["ACTIONS", "ACTION_LABELS", "BUSY", "FIND_MODEL", "GO_LIVE", "NEEDS_MODEL",
           "OPEN_ABILITY", "READY", "SAYS", "STATES", "UNAVAILABLE", "WAITING_FOR_GO",
           "for_rows", "go_choices", "name_choices", "of", "proof_says", "proofs"]
