# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The list library of Prompt Sets (okuro-produce, plan 98062cf7 P2):
#          ONE personal library of plain lists on okuro.db (table
#          prompt_lists, migration 216), used by every Module and every
#          project. CRUD; project tags checked against the projects registry
#          (the `projects` table); "Looks right" on an AI list; the refusal of
#          an AI list nobody has checked (require_checked — the expand route
#          and the run share it); "save from group": the set values of ticked
#          results of a run become a list (origin made, owner Q2 119d44b4).
#          A list stays a plain list — weights and exclusions live on the
#          Prompt (owner Q5). Nothing here names a Module, a model or a list.
#          P6: "where a list is used" (uses, use_counts) — the stored Prompts
#          and the runs said yes to whose sets name the list. ARCHIVE or
#          DELETE: an archived list leaves the library listing (GET /lists,
#          the drawer) yet stays readable by id for old Prompts and frozen
#          runs, and can come back. DELETE is always possible (owner
#          2026-11-04: "I need to be able to delete / edit / recreate lists",
#          reversing the watcher's "archive over delete"): a run keeps its
#          own frozen copy of every list it read (prompt_set_runs.lists), so
#          its record and its Made group stay whole; a stored Prompt whose
#          set lost its list says so when opened, and expand / propose refuse
#          it (require_lists, ListDeleted) until the set gets another list or
#          leaves. Archived = the column archived_at (migration
#          *_prompt_lists_archived_at.sql, which converted P6's archive tag
#          marker); NULL = live. RECREATE (an AI list only): new items from
#          the AI replace the list's items and AI record; the list as it was
#          is kept as ONE step (column before_recreate, migration
#          *_prompt_lists_before_recreate.sql) that undo_recreate brings
#          back. Only this module writes these columns.
# index:
#   class ListRefused · class UncheckedList · class NotFound
#   class ListDeleted    sets whose list exists nowhere (carried nor library)
#   def clean_items      strip, drop blanks and repeats, keep the order
#   def check_tags       project tags → the registered, active slugs
#   def create · get · get_many · all_lists · update · delete (always; runs keep their copy)
#   def archive · unarchive
#   def require_ai · recreated · undo_recreate   an AI list asked again; its one step back
#   def check            "Looks right" on an AI list (sets checked_at)
#   def require_checked  refuse an AI list whose checked_at is NULL
#   def lost_sets · require_lists   the sets whose list was deleted; refuse them
#   def from_group       ticked results of a run → a list of one set's values
#   def uses             the Prompts and runs whose sets name a list (P6)
#   def use_counts       {list id: {prompts, runs}} for many lists in two queries
# AGENT_HEADER_END -->
"""The list library. Items are short one-line strings, kept in the person's
order, each once. The rules read a list's items through
:func:`okuro.media.prompt_sets.store.list_items` — the one reader of items."""

from __future__ import annotations

import uuid
from typing import Iterable, Optional

from okuro.media.prompt_sets.model import set_order
from okuro.media.prompt_sets.store import _db, _json, _loads, _now, list_items, list_rows
from okuro.media.prompt_sets.store import outside as _outside

ORIGINS = ("yours", "ai", "made")


class ListRefused(ValueError):
    """A list the library will not keep or change, with the reason in plain words."""


class UncheckedList(ListRefused):
    """An AI list in use before the person said "Looks right" on it."""

    def __init__(self, names: list[str]):
        self.names = list(names)
        quoted = ", ".join(f"“{n}”" for n in self.names)
        if len(self.names) == 1:
            text = (f"the AI list {quoted} is not checked yet: open it and say "
                    "“Looks right” before it is used")
        else:
            text = (f"the AI lists {quoted} are not checked yet: open each and say "
                    "“Looks right” before they are used")
        super().__init__(text)


#: what a set whose list was deleted says — the chip, the canvas and the refusals
LIST_DELETED = "this set's list was deleted"


def deleted_sentence(names: list[str]) -> str:
    """"“colour”: this set's list was deleted — pick another list or remove the
    set" — one set, or every such set named in one sentence."""
    quoted = [f"“{n}”" for n in names]
    if len(quoted) == 1:
        return f"{quoted[0]}: {LIST_DELETED} — pick another list or remove the set"
    named = ", ".join(quoted[:-1]) + " and " + quoted[-1]
    return (f"{named}: these sets' lists were deleted — for each, pick another list "
            "or remove the set")


class ListDeleted(ListRefused):
    """Sets whose list exists nowhere — not among the lists carried with the
    Prompt (a request's lists, a stored Prompt's drafts) and not in the
    library (archived lists count: they stay readable by id). Nothing runs
    until each set gets another list or leaves the Prompt."""

    def __init__(self, sets):
        self.sets = [s.id for s in sets]
        self.names = [s.name for s in sets]
        super().__init__(deleted_sentence(self.names))

    def detail(self) -> dict:
        """The 422 body: the sentence, and the ids of the sets it names."""
        return {"message": str(self), "sets": list(self.sets)}


class NotFound(LookupError):
    """The thing the call names does not exist."""


def clean_items(items: Iterable[str]) -> list[str]:
    """Each item stripped; blank items dropped; a repeated item kept once, at
    its first place. An item is one line — a line break inside one is refused,
    never split (splitting would rewrite the person's item)."""
    out: dict[str, None] = {}
    for raw in items:
        text = str(raw).strip()
        if "\n" in text or "\r" in text:
            raise ListRefused(f"an item is one line, and “{text}” has a line break")
        if text:
            out.setdefault(text, None)
    return list(out)


def _name(name: Optional[str]) -> str:
    text = str(name or "").strip()
    if not text:
        raise ListRefused("a list needs a name")
    return text


def check_tags(tags: Iterable[str], *, db=None) -> list[str]:
    """The tags as kept: each an id of an ACTIVE project in the projects
    registry (the `projects` table — the same check every project-tagged
    write in okuro makes). An unknown or retired project is refused by name."""
    wanted = clean_items(tags)
    if not wanted:
        return []
    marks = ",".join("?" for _ in wanted)
    from okuro.extensions.isolation import unscoped

    rows = unscoped(db).fetchall(        # projects: okuro's catalog, never a scope's store
        f"SELECT id FROM projects WHERE active = 1 AND id IN ({marks})", tuple(wanted))
    known = {dict(r)["id"] for r in rows}
    unknown = [t for t in wanted if t not in known]
    if unknown:
        names = ", ".join(f"“{t}”" for t in unknown)
        raise ListRefused(f"there is no active project {names}")
    return wanted


def _from_row(row) -> dict:
    r = dict(row)
    return {"id": r["id"], "name": r["name"], "items": _loads(r["items"], []),
            "origin": r["origin"], "tags": _loads(r["tags"], []),
            "archived": r["archived_at"] is not None, "archived_at": r["archived_at"],
            "request": r["ai_request"], "asked": r["ai_asked"], "got": r["ai_got"],
            "provider": r["ai_provider"], "model": r["ai_model"],
            "checked_at": r["checked_at"], "source_run_id": r["source_run_id"],
            "before_recreate": _loads(r.get("before_recreate"), None),
            "created_at": r["created_at"], "updated_at": r["updated_at"]}


def create(name: str, items: Iterable[str], *, tags: Iterable[str] = (),
           origin: str = "yours", ai: Optional[dict] = None,
           source_run_id: Optional[str] = None, db=None) -> dict:
    """Keep a new list; returns it as stored (with its id).

    ``ai`` (origin ai): ``{request, asked, got, provider, model}`` — what the
    person asked for and what came back. An AI list starts unchecked
    (checked_at NULL) whatever the caller passes."""
    if origin not in ORIGINS:
        raise ListRefused(f"a list comes from one of {list(ORIGINS)}, not “{origin}”")
    d = _db(db)
    kept_name, kept_items, kept_tags = _name(name), clean_items(items), check_tags(tags, db=d)
    ai = ai or {}
    list_id = uuid.uuid4().hex
    now = _now()
    d.execute(
        "INSERT INTO prompt_lists (id, name, items, origin, tags, ai_request, ai_asked,"
        " ai_got, ai_provider, ai_model, checked_at, source_run_id, created_at, updated_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,NULL,?,?,?)",
        (list_id, kept_name, _json(kept_items), origin, _json(kept_tags),
         ai.get("request"), ai.get("asked"), ai.get("got"), ai.get("provider"),
         ai.get("model"), source_run_id, now, now))
    return get(list_id, db=d)


def _shadow(list_id: str, d) -> None:
    """Before a change inside an isolated scope: a list that lives only in normal
    okuro gets its own copy in the isolation's store (same id), which the scope
    reads from then on. okuro.db's list stays as it was."""
    outer = _outside(d)
    if outer is None or d.fetchone("SELECT 1 FROM prompt_lists WHERE id = ?", (list_id,)):
        return
    row = outer.fetchone("SELECT * FROM prompt_lists WHERE id = ?", (list_id,))
    if not row:
        return
    row = dict(row)
    mine = {r["name"] for r in d.fetchall("PRAGMA table_info(prompt_lists)")}
    cols = [c for c in row if c in mine]
    d.execute(f"INSERT INTO prompt_lists ({', '.join(cols)}) VALUES "
              f"({', '.join('?' for _ in cols)})", tuple(row[c] for c in cols))


def get(list_id: str, *, db=None) -> Optional[dict]:
    rows = list_rows([list_id], db=db)
    return _from_row(rows[0]) if rows else None


def get_many(list_ids: Iterable[str], *, db=None) -> list[dict]:
    """The stored lists among ``list_ids`` (ids not in the library are left out)."""
    ids = sorted(set(list_ids))
    if not ids:
        return []
    return [_from_row(r) for r in list_rows(ids, db=db)]


_HAS_TAG = "EXISTS (SELECT 1 FROM json_each(prompt_lists.tags) WHERE json_each.value = ?)"


def all_lists(*, tag: Optional[str] = None, archived: bool = False, db=None) -> list[dict]:
    """The library, the most recently changed first: the lists in use (not
    archived), or with ``archived`` only the archived ones; with ``tag``, only
    the lists carrying that project tag. Each carries ``used`` — ``{prompts,
    runs}`` from :func:`use_counts` (P6) — and ``researched`` (a run looked
    up a phrase of it: media/research.researched_lists)."""
    d = _db(db)
    where = ["archived_at IS NOT NULL" if archived else "archived_at IS NULL"]
    args: list = []
    if tag:
        where.append(_HAS_TAG)
        args.append(tag)
    sql = f"SELECT * FROM prompt_lists WHERE {' AND '.join(where)} ORDER BY updated_at DESC, id"
    rows = [dict(r) for r in d.fetchall(sql, tuple(args))]
    outer = _outside(d)
    if outer is not None:                 # normal okuro's lists, where no own copy shadows them
        mine = {r["id"] for r in d.fetchall("SELECT id FROM prompt_lists")}
        rows += [dict(r) for r in outer.fetchall(sql, tuple(args)) if r["id"] not in mine]
        rows.sort(key=lambda r: (str(r.get("updated_at") or ""), r["id"]), reverse=True)
    out = [_from_row(r) for r in rows]
    counts = use_counts([L["id"] for L in out], db=d)
    from okuro.media.research import researched_lists

    # research before writing (owner 2026-11-03): a list a run researched is
    # marked; its next run asks "Research again for more detail?"
    done = researched_lists([L["id"] for L in out], db=d)
    for L in out:
        L["used"] = counts.get(L["id"], {"prompts": 0, "runs": 0})
        L["researched"] = L["id"] in done
    return out


def update(list_id: str, *, name: Optional[str] = None,
           items: Optional[Iterable[str]] = None, tags: Optional[Iterable[str]] = None,
           db=None) -> Optional[dict]:
    """Change the name, the items or the tags (None = keep). Where a list came
    from, what an AI was asked and whether it was checked stay as they were.
    None when there is no such list."""
    d = _db(db)
    found = get(list_id, db=d)
    if found is None:
        return None
    _shadow(list_id, d)
    cols: list[str] = []
    args: list = []
    if name is not None:
        cols.append("name = ?")
        args.append(_name(name))
    if items is not None:
        cols.append("items = ?")
        args.append(_json(clean_items(items)))
    if tags is not None:
        cols.append("tags = ?")
        args.append(_json(check_tags(tags, db=d)))
    if cols:
        d.execute(f"UPDATE prompt_lists SET {', '.join(cols)}, updated_at = ? WHERE id = ?",
                  (*args, _now(), list_id))
    return get(list_id, db=d)


def delete(list_id: str, *, db=None) -> bool:
    """Remove a list — whatever uses it (owner 2026-11-04). A run keeps the
    frozen copy it read (prompt_set_runs.lists), so it still opens its group;
    a stored Prompt keeps its set, which says the list was deleted when
    opened (owner 2026-10-19 "B: Prompts never block"). Inside an isolation
    only the isolation's own lists: a list that lives in normal okuro is read
    there, never removed from it. False when there is no such list."""
    d = _db(db)
    found = get(list_id, db=d)
    if found is None:
        return False
    if _outside(d) is not None and not d.fetchone(
            "SELECT 1 FROM prompt_lists WHERE id = ?", (list_id,)):
        raise ListRefused(f"the list “{found['name']}” lives in normal okuro — delete it there; "
                          f"here it is only read")
    cur = d.execute("DELETE FROM prompt_lists WHERE id = ?", (list_id,))
    return bool(cur.rowcount)


def _set_archived(list_id: str, archived: bool, db) -> Optional[dict]:
    d = _db(db)
    found = get(list_id, db=d)
    if found is None:
        return None
    if found["archived"] != archived:
        _shadow(list_id, d)
        now = _now()
        d.execute("UPDATE prompt_lists SET archived_at = ?, updated_at = ? WHERE id = ?",
                  (now if archived else None, now, list_id))
    return get(list_id, db=d)


def archive(list_id: str, *, db=None) -> Optional[dict]:
    """Archive a list: it leaves GET /lists and the drawer; reading it by id
    (expand, a run, its uses) works as before. Archiving it again keeps the
    first archived_at. None when there is no such list."""
    return _set_archived(list_id, True, db)


def unarchive(list_id: str, *, db=None) -> Optional[dict]:
    """Bring an archived list back into the library. None when there is no such list."""
    return _set_archived(list_id, False, db)


#: what one recreate keeps of the list as it was (column before_recreate)
_AI_COLS = (("request", "ai_request"), ("asked", "ai_asked"), ("got", "ai_got"),
            ("provider", "ai_provider"), ("model", "ai_model"))


def _ai_list(list_id: str, d, doing: str) -> dict:
    found = get(list_id, db=d)
    if found is None:
        raise NotFound("there is no such list")
    if found["origin"] != "ai":
        raise ListRefused(f"the list “{found['name']}” was not made by AI, so there is "
                          f"nothing to {doing}")
    return found


def require_ai(list_id: str, *, db=None) -> dict:
    """The AI list ``list_id`` before a recreate asks anything: raises
    :class:`NotFound`, or :class:`ListRefused` for a list the person or Made
    wrote (only an AI list is asked again)."""
    return _ai_list(list_id, _db(db), "ask again")


def recreated(list_id: str, items: Iterable[str], *, ai: dict, db=None) -> dict:
    """"Recreate": the AI's new ``items`` REPLACE the list's items, and ``ai``
    ``{request, asked, got, provider, model}`` replaces its AI record. The
    list starts unchecked again (new items nobody has read). The list as it
    was — items, AI record, check — is kept as ONE step (before_recreate);
    a second recreate replaces that step. Name, tags, archive and origin stay."""
    d = _db(db)
    found = _ai_list(list_id, d, "ask again")
    kept = clean_items(items)
    if not kept:
        raise ListRefused("a recreated list needs at least one item")
    _shadow(list_id, d)
    before = {"items": found["items"], **{k: found[k] for k, _ in _AI_COLS},
              "checked_at": found["checked_at"], "at": _now()}
    d.execute(
        "UPDATE prompt_lists SET items = ?, ai_request = ?, ai_asked = ?, ai_got = ?,"
        " ai_provider = ?, ai_model = ?, checked_at = NULL, before_recreate = ?,"
        " updated_at = ? WHERE id = ?",
        (_json(kept), *(ai.get(k) for k, _ in _AI_COLS), _json(before), before["at"], list_id))
    return get(list_id, db=d)


def undo_recreate(list_id: str, *, db=None) -> dict:
    """"Undo recreate": the list as it was before the last recreate — its
    items, AI record and check — comes back, and the step is used up.
    Raises :class:`NotFound`, or :class:`ListRefused` when there is nothing
    to undo. An edit made after the recreate is replaced too (the step is
    the list before the recreate)."""
    d = _db(db)
    found = _ai_list(list_id, d, "undo")
    before = found.get("before_recreate")
    if not isinstance(before, dict):
        raise ListRefused(f"“{found['name']}” has no recreate to undo")
    _shadow(list_id, d)
    d.execute(
        "UPDATE prompt_lists SET items = ?, ai_request = ?, ai_asked = ?, ai_got = ?,"
        " ai_provider = ?, ai_model = ?, checked_at = ?, before_recreate = NULL,"
        " updated_at = ? WHERE id = ?",
        (_json(clean_items(before.get("items") or [])),
         *(before.get(k) for k, _ in _AI_COLS), before.get("checked_at"), _now(), list_id))
    return get(list_id, db=d)


def check(list_id: str, *, db=None) -> Optional[dict]:
    """"Looks right": the person has read an AI list. Sets checked_at once
    (saying it again keeps the first time). None when there is no such list."""
    d = _db(db)
    found = get(list_id, db=d)
    if found is None:
        return None
    if found["origin"] != "ai":
        raise ListRefused(f"the list “{found['name']}” was not made by AI, so it needs no check")
    if found["checked_at"] is None:
        _shadow(list_id, d)
        now = _now()
        d.execute("UPDATE prompt_lists SET checked_at = ?, updated_at = ? WHERE id = ?",
                  (now, now, list_id))
    return get(list_id, db=d)


def require_checked(list_rows: Iterable[dict]) -> None:
    """Refuse when any of these stored lists is an AI list nobody has checked
    (origin ai, checked_at NULL). Raises :class:`UncheckedList` naming every
    such list. Lists of other origins always pass."""
    unchecked = [r for r in list_rows
                 if r.get("origin") == "ai" and r.get("checked_at") is None]
    if unchecked:
        raise UncheckedList([r.get("name") or r.get("id") for r in unchecked])


def lost_sets(prompt, present: Iterable[str]) -> list:
    """The sets of ``prompt``, in the order of its words, whose list id is not
    among ``present`` (the ids of every list the Prompt can read)."""
    have = set(present)
    return [s for s in set_order(prompt) if s.list not in have]


def require_lists(prompt, carried: Iterable[str], *, db=None) -> None:
    """Refuse a Prompt with a set whose list was deleted: in neither
    ``carried`` (the ids of the lists sent or kept with it) nor the library.
    Raises :class:`ListDeleted` naming every such set."""
    kept = set(carried)
    wanted = {s.list for s in prompt.sets} - kept
    lost = lost_sets(prompt, kept | set(list_items(wanted, db=db)))
    if lost:
        raise ListDeleted(lost)


def from_group(run_id: str, set_id: str, asset_ids: Iterable[str], *,
               name: Optional[str] = None, tags: Iterable[str] = (), db=None) -> dict:
    """"Save their <set> as a list" (owner Q2): the ticked results of a run →
    a new list (origin made, source_run_id = the run) of the values that set
    took in those results — in the run's row order, each value once. A
    "together" set's picks count one by one. The name defaults to the set's
    name in the run's frozen Prompt."""
    d = _db(db)
    run = d.fetchone("SELECT id, prompt FROM prompt_set_runs WHERE id = ?", (run_id,))
    if not run:
        raise NotFound(f"there is no run “{run_id}”")
    wanted = clean_items(asset_ids)
    if not wanted:
        raise ListRefused("tick at least one result")
    marks = ",".join("?" for _ in wanted)
    rows = [dict(r) for r in d.fetchall(
        "SELECT idx, set_values, asset_id FROM prompt_set_rows"
        f" WHERE run_id = ? AND asset_id IN ({marks}) ORDER BY idx", (run_id, *wanted))]
    found = {r["asset_id"] for r in rows}
    outside = [a for a in wanted if a not in found]
    if outside:
        raise ListRefused(f"{len(outside)} of the ticked results are not part of this run")
    frozen = _loads(dict(run)["prompt"], {})
    sets = {s.get("id"): s for s in (frozen.get("sets") or []) if isinstance(s, dict)}
    values = [_loads(r["set_values"], {}) for r in rows]
    if set_id not in sets and not any(set_id in v for v in values):
        raise ListRefused(f"this run has no set “{set_id}”")
    label = (sets.get(set_id) or {}).get("name") or set_id
    picked: list[str] = []
    for v in values:
        value = v.get(set_id)
        if isinstance(value, list):
            picked.extend(str(x) for x in value)
        elif value is not None:
            picked.append(str(value))
    if not clean_items(picked):
        raise ListRefused(f"the ticked results carry no value of the set “{label}”")
    return create(name if str(name or "").strip() else label, picked, tags=tags,
                  origin="made", source_run_id=run_id, db=d)


# A set names its list by id (`{"list": <id>}` inside the Prompt's sets JSON).
# The stored Prompt keeps its sets in the column `sets`; a run keeps the
# Prompt it froze at the yes in `prompt`, its sets under `$.sets`.
_NAMES_LIST = ("EXISTS (SELECT 1 FROM json_each({source}) s"
               " WHERE json_extract(s.value, '$.list') = ?)")
_RUN_SETS = "r.prompt, '$.sets'"
#: a run counts once said yes to — the same line Made's groups draw
_SAID_YES = "r.state != 'proposed'"


def _words(segments, sets) -> dict:
    """The words in order and the sets whole — what the page needs to show a
    Prompt as it reads (the same shape as a Made group card's ``prompt``)."""
    return {"segments": [s for s in (segments or []) if isinstance(s, dict)],
            "sets": [s for s in (sets or []) if isinstance(s, dict)]}


def _sets_reading(list_id: str, sets) -> list[str]:
    """The names of the sets that read this list (a set without a name: its id)."""
    return [str(s.get("name") or s.get("id") or "") for s in (sets or [])
            if isinstance(s, dict) and s.get("list") == list_id]


def uses(list_id: str, *, db=None) -> Optional[dict]:
    """Where a list is used — ``{"list", "prompts", "runs"}`` (P6).

    ``prompts``: each stored Prompt with a set that reads the list,
    ``{id, name, sets (the names of those sets), prompt {segments, sets},
    updated_at}``, the most recently changed first. A deleted Prompt is gone
    from the table, so it is not counted.

    ``runs``: each run SAID YES TO whose frozen Prompt has such a set,
    ``{id, state, count, sets, prompt, made_at}``, newest first. A run still
    proposed was never said yes to and is left out (the same line Made's
    groups draw). A run keeps its frozen copy, so it still counts after its
    Prompt or the list is gone.

    None when there is no such list. Nothing here refuses a delete."""
    d = _db(db)
    if get(list_id, db=d) is None:
        return None
    prompts = [dict(r) for r in d.fetchall(
        "SELECT id, name, segments, sets, updated_at FROM prompt_sets p"
        f" WHERE {_NAMES_LIST.format(source='p.sets')} ORDER BY updated_at DESC, id",
        (list_id,))]
    runs = [dict(r) for r in d.fetchall(
        "SELECT id, state, count, prompt, created_at, confirmed_at FROM prompt_set_runs r"
        f" WHERE {_SAID_YES} AND {_NAMES_LIST.format(source=_RUN_SETS)}"
        " ORDER BY created_at DESC, id", (list_id,))]
    out_prompts = []
    for p in prompts:
        sets = _loads(p["sets"], [])
        out_prompts.append({"id": p["id"], "name": p["name"], "sets": _sets_reading(list_id, sets),
                            "prompt": _words(_loads(p["segments"], []), sets),
                            "updated_at": p["updated_at"]})
    out_runs = []
    for r in runs:
        frozen = _loads(r["prompt"], {})
        frozen = frozen if isinstance(frozen, dict) else {}
        out_runs.append({"id": r["id"], "state": r["state"], "count": int(r["count"] or 0),
                         "sets": _sets_reading(list_id, frozen.get("sets")),
                         "prompt": _words(frozen.get("segments"), frozen.get("sets")),
                         "made_at": r["confirmed_at"] or r["created_at"]})
    return {"list": list_id, "prompts": out_prompts, "runs": out_runs}


def use_counts(list_ids: Iterable[str], *, db=None) -> dict[str, dict]:
    """``{list id: {"prompts": n, "runs": m}}`` for every id asked — the same
    rule as :func:`uses` (a set's ``list``; runs said yes to), counted in two
    grouped queries instead of one scan per list."""
    ids = sorted(set(list_ids))
    out = {i: {"prompts": 0, "runs": 0} for i in ids}
    if not ids:
        return out
    d = _db(db)
    marks = ",".join("?" for _ in ids)
    pick = "json_extract(s.value, '$.list')"
    for key, sql in (
        ("prompts", f"SELECT {pick} AS list, COUNT(DISTINCT p.id) AS n"
                    f" FROM prompt_sets p, json_each(p.sets) s WHERE {pick} IN ({marks})"
                    " GROUP BY 1"),
        ("runs", f"SELECT {pick} AS list, COUNT(DISTINCT r.id) AS n"
                 f" FROM prompt_set_runs r, json_each({_RUN_SETS}) s"
                 f" WHERE {_SAID_YES} AND {pick} IN ({marks}) GROUP BY 1"),
    ):
        for row in d.fetchall(sql, tuple(ids)):
            r = dict(row)
            if r["list"] in out:
                out[r["list"]][key] = int(r["n"])
    return out
