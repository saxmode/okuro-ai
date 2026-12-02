# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The model shelf's stored rules (okuro-produce plan 4697741f M1;
#          owner decisions a53b0c2e, 53352c1a, 8e360ef3, d4d2e134): the KINDS
#          of each Module as data — drafted through the bridge from the
#          Module's own facts and confirmed by the owner (the lever-vocabulary
#          precedent: draft, then one confirm) —, the owner's FAVOURITE model
#          per (Module, kind), the BENCH per (Module, engine id) — every
#          engine kind; benched for one Module, still picked in another
#          (M1b, owner decision 1c3348c3) —, and the short kind-guess call for
#          a request whose model has no translator. Tables: migration 218;
#          the bench's Module key: migration 219. No Module, model, kind or
#          platform name here: every list is data.
# index:
#   KINDS_MAX / NAME_MAX / DESCRIPTION_MAX / PROPOSE_CAPABILITY / GUESS_CAPABILITY
#   class ShelfRefused / class ProposalFailed
#   def kind_id                (a name -> the id the guess answers with)
#   def kinds_of / confirmed_kinds (the list as stored; the guess's view)
#   def put_kinds              (a draft edit of the list — never confirmed by itself)
#   def facts_of / PROPOSE / def parse_proposal / def propose_kinds
#                              (the Module's data -> one bridge call -> a draft list,
#                               never padded, unconfirmed)
#   def confirm_kinds          (the owner's own action or a resolved gate, with edits)
#   def _choices / _shown      (favourites + bench: an isolation keeps its own;
#                               a hidden engine is never named outside one)
#   def favourite / set_favourite / clear_favourite (the owner's, per (Module, kind))
#   def benched_ids / bench_map / bench_list / bench / unbench  (per Module)
#   GUESS / def guess_by_bridge (words + kinds -> a kind id or None, remembered)
#   def recalled_by_bridge  (read-only: the kind guess_by_bridge remembers for these words, or None)
# AGENT_HEADER_END -->
"""The model shelf's data: kinds, favourites, bench.

**Kinds are data.** Each Module has its own ordered list (owner decision
53352c1a). A list is drafted — by :func:`propose_kinds` from the Module's own
facts, or by hand (:func:`put_kinds`) — and counts only once the owner
confirms it (:func:`confirm_kinds`). Any change clears the confirmation, as
for a Module's lever vocabulary: a confirmed list that changed is no longer
what the owner confirmed. Until then the kind guess treats the Module as
having no kinds — every make says "kind: unsure" and is never blocked.

**Favourites and the bench are the owner's.** okuro never sets a favourite
(decision d4d2e134: it may only suggest one). The bench is per Module
(decision 1c3348c3): an engine benched for one Module is out of okuro's
picks THERE and stays pickable by hand; every other
Module it belongs to still picks it; its files are not touched.

**Inside an isolation** (okuro.extensions.isolation) favourites and the
bench are its own — kept in its store, never okuro.db's (:func:`_choices`);
the kinds are the Module's, okuro's catalog. Outside one that shows them, a
favourite or benched engine okuro hides is never named (:func:`_shown`).

**Failure.** Readers that a make depends on (:func:`confirmed_kinds`,
:func:`favourite`, :func:`benched_ids`) never raise: a store that cannot
answer means no kinds, no favourite, nothing benched — the make goes on.
"""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from typing import Any, Callable, Iterable, Optional

#: The kind line's head and its "no clear kind" answer (never a kind id):
#: the translator's answer contract, shared by the short guess call.
from okuro.inference.recipe_translator import KIND_MARKER, KIND_UNSURE

log = logging.getLogger("okuro.ai_models.model_shelf")

#: The most kinds one Module's list holds — a technical guard (a chip row
#: and an instruction stay readable), not a product rule.
KINDS_MAX = 12
NAME_MAX = 40
DESCRIPTION_MAX = 200

#: The capability NAMES route the calls (bridge/providers): a name with no
#: routing entry falls to routing.default, so neither needs config and both
#: can be re-routed by config alone. The proposal is person-facing, once per
#: Module (standard tier); the guess runs once per make for a model without a
#: translator and answers one id ("fast-" tier, money-efficient — DP01).
PROPOSE_CAPABILITY = "module-kinds"
GUESS_CAPABILITY = "fast-kind-guess"
#: A cloud CLI spawns a process; a cold local model may load first. The
#: guess runs while a make is submitted, so it waits less: the make goes on
#: unsure rather than wait.
TIMEOUT_S = 180
GUESS_TIMEOUT_S = 60
#: why the kind guess / a kinds proposal asks okuro's gateway (the GPU page)
GUESS_PURPOSE = "Make · choosing a model"
PROPOSE_PURPOSE = "Models · proposing kinds"
#: How much of one model's facts a proposal sends (its prompt block is the
#: researched text about what it is for), and of all of them.
FACTS_PER_MODEL = 6000
FACTS_MAX = 40000

#: Test seams: the bridge call (``okuro.bridge.invoke``'s keyword signature)
#: and ``(capability) -> (provider, model) | None`` for the guess memo.
INVOKE: Optional[Callable[..., dict]] = None
ROUTE: Optional[Callable[[str], Optional[tuple]]] = None


class ShelfRefused(ValueError):
    """A change the shelf will not make, with the reason in plain words."""


class ProposalFailed(RuntimeError):
    """The language model gave no usable list of kinds; nothing was kept."""


def _db(db=None):
    if db is not None:
        return db
    from okuro.db import get_db

    return get_db()


def _choices(db=None):
    """Where the owner's shelf CHOICES — favourites and bench — are kept:
    inside an isolated scope that isolation's own store (isolation.TABLES:
    it keeps its own), else okuro.db (``db``). The Module catalog and its
    kinds stay :func:`_db`'s (isolation-make-seams, 2026-11-02: one okuro.db
    row per Module x kind, so a favourite set inside an isolation overwrote
    okuro's and named an isolation-only model outside it)."""
    from okuro.extensions.isolation import current

    iso = current()
    return iso.db() if iso is not None else _db(db)


def _shown(engine: Optional[str]) -> bool:
    """May the running work name this engine as a favourite or on the bench?
    Not one okuro hides (ai_models.hidden) outside an isolation that shows
    it — a row written in okuro.db from inside one before it kept its own
    never surfaces. Cannot tell: not shown."""
    if not engine:
        return False
    try:
        from okuro.ai_models.hidden import engine_hidden, shows_hidden

        return shows_hidden() or not engine_hidden(engine)
    except Exception as exc:  # noqa: BLE001 — fail closed
        log.debug("hidden check of %s failed: %s", engine, exc)
        return False


def _module(module_id: str, d) -> dict:
    from okuro.ai_models import recipes as R

    mod = R.get_module(str(module_id or ""), db=d)
    if mod is None:
        raise ShelfRefused(f"there is no Module {module_id!r}")
    return mod


def _event(d, module_id: str, kind: str, decision_ref: str, actor: str, surface: str,
           decision: dict) -> None:
    """One ``recipe_events`` row (``module:<id>``) — the Module decision trail
    the lever vocabulary already uses; no second audit table."""
    from okuro.ai_models.recipes import _module_event

    _module_event(d, module_id, kind, decision_ref, actor, surface, decision)


# --- kinds ----------------------------------------------------------------------------

def kind_id(text: str) -> str:
    """The id of a kind from its name (or a given id): plain lowercase
    letters and digits joined by "-" — what the kind line answers with."""
    flat = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", flat.lower()).strip("-")[:NAME_MAX].strip("-")


def _clean_kinds(items: Any, *, strict: bool) -> list[dict]:
    """``[{id, name, description}]`` in order. ``strict`` (an edit) refuses
    the first bad item with the reason; otherwise (a proposal) bad items and
    repeats are dropped, a long description is cut, and only the first
    :data:`KINDS_MAX` are kept — nothing is ever added."""
    if not isinstance(items, list):
        raise ShelfRefused("kinds are a list of {name, description}")
    out: list[dict] = []
    seen: set[str] = set()

    def bad(why: str) -> None:
        if strict:
            raise ShelfRefused(why)

    for item in items:
        if not isinstance(item, dict):
            bad("each kind is an object with a name")
            continue
        name = str(item.get("name") or "").strip()
        desc = str(item.get("description") or "").strip()
        if not name or len(name) > NAME_MAX:
            bad(f"a kind's name is 1 to {NAME_MAX} characters ({name[:60]!r})")
            continue
        if len(desc) > DESCRIPTION_MAX:
            if strict:
                bad(f"a kind's description is at most {DESCRIPTION_MAX} characters ({name!r})")
            desc = desc[:DESCRIPTION_MAX].rstrip()
        kid = kind_id(item.get("id") or name)
        if not kid or kid == KIND_UNSURE:
            bad(f"{name!r} gives no usable id")
            continue
        if kid in seen:
            bad(f"two kinds have the id {kid!r}")
            continue
        seen.add(kid)
        out.append({"id": kid, "name": name, "description": desc})
    if len(out) > KINDS_MAX:
        if strict:
            raise ShelfRefused(f"a Module holds at most {KINDS_MAX} kinds")
        out = out[:KINDS_MAX]
    return out


def _rows(module_id: str, d) -> list[dict]:
    return [dict(r) for r in d.fetchall(
        "SELECT id, name, description, position, confirmed, updated_at FROM module_kinds "
        "WHERE module = ? ORDER BY position, id", (module_id,))]


def kinds_of(module_id: str, *, db=None) -> dict:
    """``{module, kinds: [{id, name, description, position, confirmed,
    favourite}], confirmed}`` — ``confirmed`` = the owner confirmed this
    exact list (every row, and it is not empty)."""
    d = _db(db)
    mod = _module(module_id, d)
    rows = _rows(mod["id"], d)
    favs = {r["kind"]: r["engine"] for r in _choices(db).fetchall(
        "SELECT kind, engine FROM kind_favourites WHERE module = ?", (mod["id"],))
        if _shown(r["engine"])}
    return {"module": mod["id"],
            "kinds": [{"id": r["id"], "name": r["name"], "description": r["description"],
                       "position": r["position"], "confirmed": bool(r["confirmed"]),
                       "favourite": favs.get(r["id"])} for r in rows],
            "confirmed": bool(rows) and all(r["confirmed"] for r in rows)}


def confirmed_kinds(module_id: str, *, db=None) -> list[dict]:
    """The kinds the guess may answer with: ``[{id, name, description}]``
    when the owner confirmed the Module's list, else ``[]`` (no kinds: every
    make is "unsure"). Never raises — no store means no kinds."""
    try:
        rows = _rows(str(module_id or ""), _db(db))
    except Exception as exc:  # noqa: BLE001 — a make never waits on the shelf
        log.debug("kinds of %s unreadable: %s", module_id, exc)
        return []
    if not rows or not all(r["confirmed"] for r in rows):
        return []
    return [{"id": r["id"], "name": r["name"], "description": r["description"]} for r in rows]


def _replace(d, module_id: str, kinds: list[dict], *, confirmed: bool) -> None:
    d.execute("DELETE FROM module_kinds WHERE module = ?", (module_id,))
    for pos, k in enumerate(kinds):
        d.execute("INSERT INTO module_kinds (module, id, name, description, position, confirmed) "
                  "VALUES (?, ?, ?, ?, ?, ?)",
                  (module_id, k["id"], k["name"], k["description"], pos, int(confirmed)))


def put_kinds(module_id: str, kinds: list, *, actor: str = "", db=None) -> dict:
    """Replace a Module's list with ``kinds`` as a DRAFT (unconfirmed): an
    edit by hand. Refuses a bad item, a repeated id or more than
    :data:`KINDS_MAX`. ``[]`` empties the list."""
    d = _db(db)
    mod = _module(module_id, d)
    rows = _clean_kinds(kinds, strict=True)
    with d.transaction():
        _replace(d, mod["id"], rows, confirmed=False)
        _event(d, mod["id"], "kinds_draft", f"draft:{actor or 'api'}", actor, "code",
               {"kinds": [k["id"] for k in rows]})
    return kinds_of(mod["id"], db=d)


# --- a proposal from the Module's own data --------------------------------------------

#: The ONE proposal instruction. It knows no Module, model or kind: the facts
#: that follow it are the only subject. Sent as the prompt itself (some
#: routes drop a system prompt — the Prompt Sets list precedent).
PROPOSE = (
    "The facts below describe one generator (a Module) and the models that run in it: "
    "what it makes, and for each model what its researched notes say it is for and "
    "weak at. List the KINDS of results people ask this Module for, where the kind "
    "changes which model suits best. Use only what the facts support; never name a "
    "model. Give at most {max} kinds, fewer when the facts support fewer. Each kind: "
    "a name of one to three words and one short sentence describing it. Answer with "
    'JSON only: {{"kinds": [{{"name": "...", "description": "..."}}]}}')


def facts_of(module: dict, *, db=None) -> dict:
    """What a proposal reads — data in, data out: the Module row's own
    contract and, for each model with a live or tested Recipe in it (its
    newest such version), the Recipe's prompt block (the researched notes on
    how the model reads words and what it is for), weaknesses and sources.
    Cut to :data:`FACTS_PER_MODEL` per model and :data:`FACTS_MAX` in all."""
    from okuro.ai_models import recipes as R

    d = _db(db)
    best: dict[str, dict] = {}
    for r in R.list_recipes(module=module["id"], db=d):
        if r.get("status") not in (R.LIVE, R.TESTED):
            continue
        cur = best.get(r["model_ref"])
        rank = (r["status"] == R.LIVE, int(r["version"]))
        if cur is None or rank > (cur["status"] == R.LIVE, int(cur["version"])):
            best[r["model_ref"]] = r
    models, used = [], 0
    for ref in sorted(best):
        r = best[ref]
        notes = json.dumps({"prompt": r.get("prompt") or {},
                            "weaknesses": r.get("weaknesses") or [],
                            "sources": r.get("sources") or []},
                           ensure_ascii=False, default=str)[:FACTS_PER_MODEL]
        if used + len(notes) > FACTS_MAX:
            break
        used += len(notes)
        models.append({"model": ref, "status": r["status"], "notes": notes})
    return {"module": {"id": module["id"], "label": module.get("label"),
                       "output": (module.get("output") or {}).get("type"),
                       "modes": list(module.get("modes") or []),
                       "user_params": sorted((module.get("user_params") or {}).keys())},
            "models": models}


def _json_in(text: str) -> Any:
    """The JSON value an answer carries (a fenced block or bare), else None."""
    s = str(text or "").strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", s, re.DOTALL)
    if fence:
        s = fence.group(1).strip()
    for cand in (s, s[s.find("{"):s.rfind("}") + 1] if "{" in s else "",
                 s[s.find("["):s.rfind("]") + 1] if "[" in s else ""):
        if not cand:
            continue
        try:
            return json.loads(cand)
        except (TypeError, ValueError):
            continue
    return None


def parse_proposal(text: str) -> list[dict]:
    """The kinds an answer lists, in its order — ``{"kinds": [...]}`` or a
    bare list; bad items and repeats dropped, nothing added (never padded)."""
    got = _json_in(text)
    items = got.get("kinds") if isinstance(got, dict) else got
    if not isinstance(items, list):
        return []
    return _clean_kinds(items, strict=False)


def _bridge(**kwargs) -> dict:
    if INVOKE is not None:
        return INVOKE(**kwargs)
    from okuro.bridge import invoke

    return invoke(**kwargs)


def propose_kinds(module_id: str, *, force: bool = False, actor: str = "", db=None) -> dict:
    """Ask the language model for a draft list of kinds from the Module's own
    facts (:func:`facts_of`) and keep it UNCONFIRMED — exactly what came
    back, never padded. A list the owner confirmed is not replaced unless
    ``force``. Returns :func:`kinds_of` plus ``proposed: {asked, got,
    provider, model}``. Raises :class:`ShelfRefused` (no such Module, a
    confirmed list) or :class:`ProposalFailed` (no usable answer — nothing
    kept)."""
    d = _db(db)
    mod = _module(module_id, d)
    if kinds_of(mod["id"], db=d)["confirmed"] and not force:
        raise ShelfRefused("the owner confirmed this Module's kinds; a proposal would replace "
                           "them — ask again with force")
    facts = facts_of(mod, db=d)
    prompt = (PROPOSE.format(max=KINDS_MAX) + "\n\nThe facts:\n"
              + json.dumps(facts, indent=1, ensure_ascii=False, default=str))
    try:
        from okuro.bridge.local import asking_for

        with asking_for(PROPOSE_PURPOSE):        # why a local model is asked (GPU page)
            r = _bridge(prompt=prompt, capability=PROPOSE_CAPABILITY, timeout=TIMEOUT_S,
                        tool=True)
    except Exception as exc:  # noqa: BLE001 — every failure is said, nothing kept
        raise ProposalFailed(f"the language model could not propose kinds "
                             f"({type(exc).__name__}: {exc}); nothing was kept") from exc
    if not r.get("success"):
        raise ProposalFailed(f"the language model could not propose kinds "
                             f"({r.get('error') or 'no answer'}); nothing was kept")
    kinds = parse_proposal(r.get("output") or "")
    if not kinds:
        raise ProposalFailed("the language model answered with no usable kind; nothing was kept")
    got = {"asked": KINDS_MAX, "got": len(kinds), "provider": r.get("provider"),
           "model": r.get("model")}
    with d.transaction():
        _replace(d, mod["id"], kinds, confirmed=False)
        _event(d, mod["id"], "kinds_propose", f"draft:{actor or 'proposal'}", actor, "code",
               {**got, "kinds": [k["id"] for k in kinds],
                "models": [m["model"] for m in facts["models"]]})
    return {**kinds_of(mod["id"], db=d), "proposed": got}


def confirm_kinds(module_id: str, decision_ref: str, *, kinds: Optional[list] = None,
                  surface: str = "mcp", actor: str = "", db=None, tasks_dir=None,
                  caller_task_id: str = "") -> dict:
    """The owner confirms a Module's list — the one given (``kinds``: his
    edits, kept as given) or the one stored. The same rule as the lever
    vocabulary's confirm: ``decision_ref`` is the owner's own action
    (``owner:<surface>:…``, owner surfaces only) or a RESOLVED gate the
    owner answered — an agent cannot confirm for him. One ``recipe_events``
    row (``kinds_confirm``) records the confirmed ids. Raises
    :class:`okuro.ai_models.recipes.DecisionRefused` for a decision that does
    not verify (nothing changes)."""
    from okuro.ai_models import recipes as R

    d = _db(db)
    mod = _module(module_id, d)
    rows = (_clean_kinds(kinds, strict=True) if kinds is not None
            else [{"id": k["id"], "name": k["name"], "description": k["description"]}
                  for k in kinds_of(mod["id"], db=d)["kinds"]])
    if not rows:
        raise ShelfRefused(f"Module {mod['id']} has no kinds to confirm")
    # the owner's own answer, at any gate — no subject to match (as for the
    # lever vocabulary: the owner answered, the list is what he confirms)
    decision = R.check_decision_ref(decision_ref, surface=surface, tasks_dir=tasks_dir,
                                    purpose="any", caller_task_id=caller_task_id)
    with d.transaction():
        _replace(d, mod["id"], rows, confirmed=True)
        _event(d, mod["id"], "kinds_confirm", decision_ref, actor, surface,
               {**decision, "kinds": [k["id"] for k in rows]})
    return kinds_of(mod["id"], db=d)


# --- favourites ---------------------------------------------------------------------

def favourite(module_id: str, kind: Optional[str], *, db=None) -> Optional[str]:
    """The owner's favourite engine for this kind of this Module, or None.
    Never raises."""
    if not kind:
        return None
    try:
        row = _choices(db).fetchone(
            "SELECT engine FROM kind_favourites WHERE module = ? AND kind = ?",
            (str(module_id or ""), str(kind)))
    except Exception as exc:  # noqa: BLE001
        log.debug("favourite of %s/%s unreadable: %s", module_id, kind, exc)
        return None
    return row["engine"] if row and _shown(row["engine"]) else None


def set_favourite(module_id: str, kind: str, engine: str, *,
                  engines: Optional[Iterable[str]] = None, db=None) -> dict:
    """The owner's favourite for one kind: ``engine`` is used whenever that
    kind is made (a pin for one make still wins). The kind must be in the
    Module's list; ``engines`` (the Module's engine ids, when the caller
    knows them) must hold ``engine``. Returns :func:`kinds_of`."""
    d = _db(db)
    mod = _module(module_id, d)
    engine = str(engine or "").strip()
    if not engine:
        raise ShelfRefused("say which model is the favourite")
    if kind not in {k["id"] for k in _rows(mod["id"], d)}:
        raise ShelfRefused(f"{kind!r} is not a kind of {mod['label']}")
    if engines is not None and engine not in set(engines):
        raise ShelfRefused(f"{engine!r} is not a model of {mod['label']}")
    _choices(db).execute(
        "INSERT INTO kind_favourites (module, kind, engine) VALUES (?, ?, ?) "
        "ON CONFLICT(module, kind) DO UPDATE SET engine = excluded.engine, "
        "updated_at = datetime('now')", (mod["id"], kind, engine))
    return kinds_of(mod["id"], db=d)


def clear_favourite(module_id: str, kind: str, *, db=None) -> dict:
    """No favourite for this kind any more (okuro's suggestion takes over)."""
    d = _db(db)
    mod = _module(module_id, d)
    _choices(db).execute("DELETE FROM kind_favourites WHERE module = ? AND kind = ?",
                         (mod["id"], kind))
    return kinds_of(mod["id"], db=d)


# --- the bench (per Module: owner decision 1c3348c3 (2), migration 219) ---------------

def benched_ids(module_id: str, *, db=None) -> set[str]:
    """The engine ids the owner benched for this Module. Never raises (no
    store: nothing benched)."""
    try:
        return {r["engine"] for r in _choices(db).fetchall(
            "SELECT engine FROM engine_bench WHERE module = ?", (str(module_id or ""),))}
    except Exception as exc:  # noqa: BLE001
        log.debug("bench of %s unreadable: %s", module_id, exc)
        return set()


def bench_map(*, db=None) -> dict[str, set[str]]:
    """Every Module's bench in one read: Module id -> its benched engine ids
    (the ability map's view). Never raises (no store: nothing benched)."""
    try:
        rows = _choices(db).fetchall("SELECT module, engine FROM engine_bench")
    except Exception as exc:  # noqa: BLE001
        log.debug("bench unreadable: %s", exc)
        return {}
    out: dict[str, set[str]] = {}
    for r in rows:
        out.setdefault(r["module"], set()).add(r["engine"])
    return out


def bench_list(module_id: str, *, db=None) -> list[dict]:
    """The Module's bench, oldest first: ``[{engine, benched_at}]``."""
    d = _db(db)
    mod = _module(module_id, d)
    return [dict(r) for r in _choices(db).fetchall(
        "SELECT engine, benched_at FROM engine_bench WHERE module = ? "
        "ORDER BY benched_at, engine", (mod["id"],)) if _shown(r["engine"])]


def bench(module_id: str, engine: str, *, engines: Optional[Iterable[str]] = None,
          db=None) -> dict:
    """Out of okuro's picks FOR THIS MODULE — still pickable by hand, its
    files stay, and every other Module it belongs to still picks it.
    ``engines`` (the Module's engine ids, when the caller knows them) must
    hold ``engine`` — the rule a favourite follows."""
    d = _db(db)
    mod = _module(module_id, d)
    engine = str(engine or "").strip()
    if not engine:
        raise ShelfRefused("say which model goes on the bench")
    if engines is not None and engine not in set(engines):
        raise ShelfRefused(f"{engine!r} is not a model of {mod['label']}")
    _choices(db).execute("INSERT OR IGNORE INTO engine_bench (module, engine) VALUES (?, ?)",
                         (mod["id"], engine))
    return {"module": mod["id"], "engine": engine, "benched": True}


def unbench(module_id: str, engine: str, *, db=None) -> dict:
    """Back in okuro's picks for this Module."""
    d = _db(db)
    mod = _module(module_id, d)
    engine = str(engine or "")
    _choices(db).execute("DELETE FROM engine_bench WHERE module = ? AND engine = ?",
                         (mod["id"], engine))
    return {"module": mod["id"], "engine": engine, "benched": False}


# --- the short guess call (a request whose model has no translator) ----------------

#: The ONE guess instruction. The kinds are the Module's data; nothing here
#: names one. Sent as the prompt itself (some routes drop a system prompt).
GUESS = ("Which kind of result do these words ask for? Answer with one line only: {marker} "
         "followed by the one id from the list that fits the words best, or {marker} "
         "{unsure} when no id clearly fits.\n\nThe kinds (id — name: description):\n{kinds}")


def _route(capability: str) -> Optional[tuple[str, str]]:
    try:
        if ROUTE is not None:
            got = ROUTE(capability)
        else:
            from okuro.bridge.providers import resolve_provider

            got = resolve_provider(capability, None)
    except Exception:  # noqa: BLE001 — no route: ask without the memo
        return None
    if not got or not got[0]:
        return None
    return str(got[0]), str(got[1] or "")


def recalled_by_bridge(words: str, kinds: list[dict]) -> Optional[str]:
    """The kind :func:`guess_by_bridge` REMEMBERS for these words and kinds on
    the route it would ask now, or None — read only: no call, nothing stored
    (class A11: words the person did not type are never guessed)."""
    from okuro.inference import recipe_translator as T

    words = str(words or "").strip()
    if not words or not kinds:
        return None
    head = GUESS.format(marker=KIND_MARKER, unsure=KIND_UNSURE, kinds=T.kinds_text(kinds))
    from okuro.inference.prompt_assistant import route as assistant

    planned = assistant() or _route(GUESS_CAPABILITY)
    if not planned:
        return None
    known, kind = T.recall_kind(T.memo_key(head, words, *planned))
    return kind if known else None


def guess_by_bridge(words: str, kinds: list[dict]) -> dict:
    """One short call: which of ``kinds`` do ``words`` ask for?
    ``{"kind": id | None, "via": "bridge", "reuse": fresh | reused,
    "provider", "model"}``. The answer is read with the translator's strict
    kind-line reader; anything else is None (unsure). Remembered like a
    translation (the same words, kinds and route answer from the memo).
    Never raises: a failed call is None, and is not remembered."""
    from okuro.inference import recipe_translator as T

    out: dict = {"kind": None, "via": "bridge", "reuse": None, "provider": None,
                 "model": None}
    words = str(words or "").strip()
    if not words or not kinds:
        return out
    head = GUESS.format(marker=KIND_MARKER, unsure=KIND_UNSURE, kinds=T.kinds_text(kinds))
    from okuro.inference.prompt_assistant import route as assistant

    named = assistant()                          # the switch on Make: never the bridge's route
    planned = named or _route(GUESS_CAPABILITY)
    if planned:
        known, kind = T.recall_kind(T.memo_key(head, words, *planned))
        if known:
            return {**out, "kind": kind, "reuse": "reused", "provider": planned[0],
                    "model": planned[1]}
    try:
        from okuro.bridge.local import asking_for

        with asking_for(GUESS_PURPOSE):          # why a local model is asked (GPU page)
            r = _bridge(prompt=head + "\n\nThe words:\n" + words, capability=GUESS_CAPABILITY,
                        timeout=GUESS_TIMEOUT_S, tool=True,
                        **(dict(zip(("provider", "model"), named)) if named else {}))
    except Exception as exc:  # noqa: BLE001 — a guess never blocks a make
        log.warning("kind guess failed: %s", exc)
        return out
    if not r.get("success"):
        log.warning("kind guess failed: %s", r.get("error") or "no answer")
        return out
    _rest, kind = T.split_kind_line(str(r.get("output") or ""), kinds)
    out.update(kind=kind, reuse="fresh", provider=r.get("provider"), model=r.get("model"))
    if r.get("provider"):
        out["kind"] = T.remember_kind(
            T.memo_key(head, words, str(r["provider"]), str(r.get("model") or "")), words,
            kind, via="bridge", provider=str(r["provider"]), model=str(r.get("model") or ""))
    return out


__all__ = ["DESCRIPTION_MAX", "GUESS", "GUESS_CAPABILITY", "GUESS_PURPOSE", "PROPOSE_PURPOSE", "INVOKE", "KINDS_MAX", "NAME_MAX",
           "PROPOSE", "PROPOSE_CAPABILITY", "ProposalFailed", "ROUTE", "ShelfRefused", "bench",
           "bench_list", "bench_map", "benched_ids", "clear_favourite", "confirm_kinds", "confirmed_kinds",
           "facts_of", "favourite", "guess_by_bridge", "kind_id", "kinds_of",
           "parse_proposal", "propose_kinds", "put_kinds", "set_favourite", "unbench"]
