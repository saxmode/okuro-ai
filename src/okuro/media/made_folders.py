# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: MADE FOLDERS — the user's own folders over Made's results (migration
#          233): a tree that nests, persists while empty and is organised by
#          drag and drop; one folder per result, like a file. Every call reads
#          the asset store's database (assets.store.get_db), so an isolated
#          scope has folders of its own and never sees okuro's.
#          Deleting a folder never loses a result: its results and child
#          folders go to its parent. TRIES: the results of model test runs
#          (an onboarding's test batches, recipe.mode "test"), one entry per
#          model — derived, never written — so everything one onboarding made
#          can be filed or moved in one go. Made's sidebar no longer shows the
#          Tries (owner 2026-11-17: no model's name in the list) — it shows
#          Runs by name (media/made_runs.named); tries() stays for agents.
#          A folder is never named after a model.
#          Inside an isolation its folders may hold normal okuro's results
#          (read through, media/made_scope): filing one writes this store's
#          membership row only; tree, item_ids, the Tries and models_of read
#          both stores, and scope_sql(members=) applies this store's folders
#          to okuro.db's rows by id.
# index:
#   NONE / DEEP / RUN / MAX_NAME / class FolderError
#   def tree / create / rename / move / delete
#   def put / folder_of / subtree / item_ids / path_of / ensure_path
#   def tries / try_ids / models_of
#   def scope_sql            (Made's list condition for a folder / NONE / a Try)
# AGENT_HEADER_END -->
"""Made folders: the user's own folders over Made, and the Tries."""

from __future__ import annotations

import uuid
from typing import Any, Iterable, Optional

#: Made's "not in a folder" view.
NONE = "none"
#: ``folder`` = DEEP + id: that folder's results and every folder's below it.
DEEP = "tree:"
#: ``folder`` = RUN + a run's key: that run's results (media/made_runs) — what
#: Made's Runs list shows when one is picked (owner 2026-11-17).
RUN = "run:"
MAX_NAME = 120
#: A model test run's result (an onboarding's test batch): recipe.mode.
_TEST = "json_extract(a.meta, '$.recipe.mode') = 'test'"
_ENGINE = "json_extract(a.meta, '$.recipe.engine')"


class FolderError(ValueError):
    """A folder call that cannot be done (unknown folder, empty name, a cycle)."""


def _db(db: Any):
    if db is not None:
        return db
    from okuro.assets import store

    return store.get_db()


def _name(name: Optional[str]) -> str:
    clean = " ".join(str(name or "").split())[:MAX_NAME]
    if not clean:
        raise FolderError("a folder needs a name")
    return clean


def _get(db, folder_id: Optional[str]) -> Optional[dict]:
    if not folder_id:
        return None
    row = db.fetchone("SELECT * FROM made_folders WHERE id = ?", (str(folder_id),))
    if not row:
        raise FolderError(f"there is no folder {folder_id!r}")
    return dict(row)


def tree(*, db: Any = None) -> list[dict]:
    """Every folder ``{id, name, parent_id, sort, count, total, latest,
    models}`` — ``count`` = the results directly in it, ``total`` = in it and
    every folder below it, ``latest`` = when the newest of those was made
    (UTC ``YYYY-MM-DDTHH:MM:SSZ``, None for an empty subtree; what "newest
    first" sorts by — owner 2026-11-04), ``models`` = the models that made
    them, ``[{name, count}]`` most first, each named as every page names it
    (make.model_named, THE one reader) — what a folder named after its model
    is shown as (owner 2026-11-05: the humanized model names) — ordered by
    sort, then name."""
    from okuro.media.made import MADE_AT_SQL, _memo
    from okuro.media.made_runs import MODEL_SQL

    db = _db(db)
    rows = [dict(r) for r in db.fetchall(
        "SELECT f.id, f.name, f.parent_id, f.sort, f.created_at, "
        f"COUNT(a.id) AS count, MAX({MADE_AT_SQL}) AS latest "
        "FROM made_folders f LEFT JOIN made_folder_items i ON i.folder_id = f.id "
        "LEFT JOIN assets a ON a.id = i.asset_id "
        "GROUP BY f.id ORDER BY f.sort, f.name COLLATE NOCASE")]
    own_models: dict[str, dict[Optional[str], int]] = {}
    for m in db.fetchall(
            f"SELECT i.folder_id AS f, {MODEL_SQL} AS m, COUNT(*) AS n "
            "FROM made_folder_items i JOIN assets a ON a.id = i.asset_id "
            "GROUP BY i.folder_id, m"):
        own_models.setdefault(m["f"], {})[m["m"]] = int(m["n"])
    _count_normal(rows, own_models, db)
    kids: dict[Optional[str], list[dict]] = {}
    for r in rows:
        r["latest"] = str(r["latest"])[:19].replace(" ", "T") if r["latest"] else None
        kids.setdefault(r["parent_id"], []).append(r)

    def roll(r: dict, seen: set) -> tuple[int, Optional[str], dict]:
        total, latest = int(r["count"] or 0), r["latest"]
        models = dict(own_models.get(r["id"], {}))
        for c in kids.get(r["id"], []):
            if c["id"] in seen:              # a cycle in the data: count it once
                continue
            seen.add(c["id"])
            t, la, ms = roll(c, seen)
            total += t
            latest = max(filter(None, (latest, la)), default=None)
            for k, n in ms.items():
                models[k] = models.get(k, 0) + n
        r["total"] = total
        return total, latest, models

    from okuro.media import make

    memo: dict = {}
    rolled = {r["id"]: roll(r, {r["id"]}) for r in rows}
    for r in rows:
        _t, latest, models = rolled[r["id"]]
        r["latest"] = f"{latest}Z" if latest else None
        named: dict[str, int] = {}
        for mid, n in models.items():
            nm = _memo(memo, ("folder-model", mid), lambda mid=mid: make.model_named(
                {"meta": {"run": {"model_ref": mid}}},
                name=lambda x: _memo(memo, ("pick-name", x), lambda: make.engine_name(x)))["name"])
            if nm:
                named[nm] = named.get(nm, 0) + n
        r["models"] = [{"name": k, "count": v}
                       for k, v in sorted(named.items(), key=lambda kv: (-kv[1], kv[0]))]
    return rows


def _count_normal(rows: list[dict], own_models: dict, db: Any) -> None:
    """Inside an isolation: its folders' results that are normal okuro's (read
    through, made_scope — filed here by a membership row of this store only)
    count in :func:`tree` like its own — count, newest, models."""
    import json

    from okuro.media.made import MADE_AT_SQL, NOT_DELETED
    from okuro.media.made_runs import MODEL_SQL
    from okuro.media.made_scope import normal_of

    normal = normal_of(db)
    if normal is None:
        return
    held = [dict(r) for r in db.fetchall(
        "SELECT folder_id, asset_id FROM made_folder_items "
        "WHERE asset_id NOT IN (SELECT id FROM assets)")]
    if not held:
        return
    facts = {r["id"]: r for r in normal.fetchall(
        f"SELECT a.id, {MADE_AT_SQL} AS t, {MODEL_SQL} AS m FROM assets a "
        f"WHERE a.id IN (SELECT value FROM json_each(?)) AND {NOT_DELETED}",
        (json.dumps([h["asset_id"] for h in held]),))}
    by_id = {r["id"]: r for r in rows}
    for h in held:
        fact, row = facts.get(h["asset_id"]), by_id.get(h["folder_id"])
        if fact is None or row is None:
            continue
        row["count"] = int(row["count"] or 0) + 1
        if fact["t"] and (not row["latest"] or str(fact["t"]) > str(row["latest"])):
            row["latest"] = fact["t"]
        models = own_models.setdefault(h["folder_id"], {})
        models[fact["m"]] = models.get(fact["m"], 0) + 1


def create(name: str, parent_id: Optional[str] = None, *, db: Any = None) -> dict:
    db = _db(db)
    _get(db, parent_id)
    fid = str(uuid.uuid4())
    db.execute("INSERT INTO made_folders (id, name, parent_id) VALUES (?, ?, ?)",
               (fid, _name(name), parent_id or None))
    return {"id": fid, "name": _name(name), "parent_id": parent_id or None, "sort": 0, "count": 0}


def rename(folder_id: str, name: str, *, db: Any = None) -> None:
    db = _db(db)
    _get(db, folder_id)
    db.execute("UPDATE made_folders SET name = ? WHERE id = ?", (_name(name), folder_id))


def subtree(folder_id: str, *, db: Any = None) -> list[str]:
    """``folder_id`` and every folder below it, parents first."""
    db = _db(db)
    out, todo = [], [str(folder_id)]
    while todo:
        cur = todo.pop(0)
        if cur in out:
            continue
        out.append(cur)
        todo += [r["id"] for r in db.fetchall(
            "SELECT id FROM made_folders WHERE parent_id = ?", (cur,))]
    return out


def move(folder_id: str, parent_id: Optional[str], *, db: Any = None) -> None:
    """Re-parent a folder (None = top level). Refuses its own subtree."""
    db = _db(db)
    _get(db, folder_id)
    _get(db, parent_id)
    if parent_id and parent_id in subtree(folder_id, db=db):
        raise FolderError("a folder cannot go inside itself")
    db.execute("UPDATE made_folders SET parent_id = ? WHERE id = ?",
               (parent_id or None, folder_id))


def delete(folder_id: str, *, with_subfolders: bool = False, db: Any = None) -> dict:
    """Delete a folder (and, ``with_subfolders``, every folder below it). Its
    results — and, without ``with_subfolders``, its child folders — go to its
    parent: a result is never lost. ``{deleted: [folder ids], results: n}``."""
    db = _db(db)
    row = _get(db, folder_id)
    parent = row["parent_id"]
    gone = subtree(folder_id, db=db) if with_subfolders else [str(folder_id)]
    ph = ",".join("?" for _ in gone)
    with db.write():
        if not with_subfolders:
            db.execute("UPDATE made_folders SET parent_id = ? WHERE parent_id = ?",
                       (parent, folder_id))
        if parent:
            cur = db.execute(f"UPDATE made_folder_items SET folder_id = ? "
                             f"WHERE folder_id IN ({ph})", (parent, *gone))
        else:
            cur = db.execute(f"DELETE FROM made_folder_items WHERE folder_id IN ({ph})",
                             tuple(gone))
        db.execute(f"DELETE FROM made_folders WHERE id IN ({ph})", tuple(gone))
    return {"deleted": gone, "results": int(getattr(cur, "rowcount", 0) or 0)}


def put(asset_ids: Iterable[str], folder_id: Optional[str], *, db: Any = None) -> int:
    """File results into ``folder_id`` (None = out of every folder). Ids the
    store does not hold are skipped — inside an isolation, normal okuro's
    results it reads through count as held: filing one writes this store's
    membership row only, never okuro.db. Returns how many were filed."""
    from okuro.extensions.isolation import normal_store
    from okuro.media.made_scope import by_ids

    db = _db(db)
    _get(db, folder_id)
    ids = [str(a) for a in dict.fromkeys(asset_ids or []) if a]
    if not ids:
        return 0
    found = by_ids(ids, db, cols="a.id", through=normal_store(db))
    known = [a for a in ids if a in found]
    with db.write():
        for aid in known:
            if folder_id:
                db.execute("INSERT OR REPLACE INTO made_folder_items (asset_id, folder_id) "
                           "VALUES (?, ?)", (aid, folder_id))
            else:
                db.execute("DELETE FROM made_folder_items WHERE asset_id = ?", (aid,))
    return len(known)


def folder_of(asset_ids: Iterable[str], *, db: Any = None) -> dict[str, str]:
    """asset id -> the folder it sits in (absent = in none)."""
    db = _db(db)
    ids = [str(a) for a in asset_ids or []]
    out: dict[str, str] = {}
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        ph = ",".join("?" for _ in part)
        for r in db.fetchall(f"SELECT asset_id, folder_id FROM made_folder_items "
                             f"WHERE asset_id IN ({ph})", tuple(part)):
            out[r["asset_id"]] = r["folder_id"]
    return out


def item_ids(folder_id: str, *, with_subfolders: bool = True, db: Any = None) -> list[str]:
    """The results in a folder (and below it), newest first."""
    from okuro.media.made_scope import by_ids, from_normal, normal_of

    db = _db(db)
    _get(db, folder_id)
    folders = subtree(folder_id, db=db) if with_subfolders else [str(folder_id)]
    ph = ",".join("?" for _ in folders)
    if normal_of(db) is None:
        return [r["id"] for r in db.fetchall(
            f"SELECT a.id FROM made_folder_items i JOIN assets a ON a.id = i.asset_id "
            f"WHERE i.folder_id IN ({ph}) ORDER BY a.created_at DESC", tuple(folders))]
    # inside an isolation: its own results and normal okuro's read through
    held = [r["asset_id"] for r in db.fetchall(
        f"SELECT asset_id FROM made_folder_items WHERE folder_id IN ({ph})", tuple(folders))]
    rows = by_ids(held, db, cols="a.id, a.created_at, a.rowid AS rid")
    return [r["id"] for r in sorted(rows.values(), key=lambda r: (
        str(r["created_at"] or ""), 0 if from_normal(r) else 1, int(r["rid"])), reverse=True)]


def path_of(folder_id: Optional[str], *, db: Any = None) -> list[str]:
    """The folder's names from the top level down (``[]`` for None)."""
    db = _db(db)
    names, seen, cur = [], set(), folder_id
    while cur and cur not in seen:
        seen.add(cur)
        row = db.fetchone("SELECT name, parent_id FROM made_folders WHERE id = ?", (cur,))
        if not row:
            break
        names.insert(0, row["name"])
        cur = row["parent_id"]
    return names


def ensure_path(names: Iterable[str], *, db: Any = None) -> Optional[str]:
    """The folder at ``names`` (top level down), made where missing; None for
    an empty path. Matches an existing folder by name under the same parent."""
    db = _db(db)
    parent: Optional[str] = None
    for raw in names or []:
        name = _name(raw)
        row = db.fetchone(
            "SELECT id FROM made_folders WHERE name = ? AND "
            + ("parent_id = ?" if parent else "parent_id IS NULL")
            + " ORDER BY created_at LIMIT 1", (name, parent) if parent else (name,))
        parent = row["id"] if row else create(name, parent, db=db)["id"]
    return parent


def tries(*, db: Any = None) -> list[dict]:
    """``[{engine, name, count, last}]`` — one entry per model that has test
    results (an onboarding's test batches), newest first."""
    from okuro.media.made import NOT_DELETED
    from okuro.media.made_scope import normal_of

    db = _db(db)
    sql = (f"SELECT {_ENGINE} AS engine, COUNT(*) AS count, MAX(a.created_at) AS last "
           f"FROM assets a WHERE {_TEST} AND {NOT_DELETED} AND {_ENGINE} IS NOT NULL "
           f"GROUP BY {_ENGINE} ORDER BY last DESC")
    rows = db.fetchall(sql)
    normal = normal_of(db)
    if normal is not None:
        # inside an isolation: normal okuro's Tries too (read through), one entry per model
        both: dict[str, dict] = {}
        for r in [*map(dict, rows), *map(dict, normal.fetchall(sql))]:
            hit = both.setdefault(r["engine"], {"engine": r["engine"], "count": 0, "last": None})
            hit["count"] += int(r["count"])
            hit["last"] = max(filter(None, (hit["last"], r["last"])), default=None)
        rows = sorted(both.values(), key=lambda r: str(r["last"] or ""), reverse=True)
    try:
        from okuro.media.make import engine_name
    except Exception:  # noqa: BLE001 — a name is a nicety; the id still reads
        engine_name = None  # type: ignore[assignment]
    out = []
    for r in rows:
        eid = r["engine"]
        name = None
        if engine_name is not None:
            try:
                name = engine_name(eid)
            except Exception:  # noqa: BLE001
                name = None
        out.append({"engine": eid, "name": name or eid, "count": int(r["count"]),
                    "last": r["last"]})
    return out


def try_ids(engine: str, *, db: Any = None) -> list[str]:
    """The test results of one model, newest first."""
    from okuro.media.made import NOT_DELETED
    from okuro.media.made_scope import normal_of

    db = _db(db)
    sql = (f"SELECT a.id, a.created_at, a.rowid AS rid FROM assets a WHERE {_TEST} AND {NOT_DELETED} "
           f"AND {_ENGINE} = ? ORDER BY a.created_at DESC")
    normal = normal_of(db)
    if normal is None:
        return [r["id"] for r in db.fetchall(sql, (str(engine),))]
    # inside an isolation: its own test results and normal okuro's, newest first
    rows = [(dict(r), 1) for r in db.fetchall(sql, (str(engine),))]
    rows += [(dict(r), 0) for r in normal.fetchall(sql, (str(engine),))]
    rows.sort(key=lambda x: (str(x[0]["created_at"] or ""), x[1], int(x[0]["rid"])), reverse=True)
    return [r["id"] for r, _ in rows]


def models_of(asset_ids: Iterable[str], *, db: Any = None) -> dict[str, str]:
    """asset id -> the model that made it (media/make.model_of; absent = none
    recorded) — what an action that names a result's model needs."""
    from okuro.assets import store
    from okuro.media.made_scope import by_ids
    from okuro.media.make import model_of

    db = _db(db)
    ids = [str(a) for a in asset_ids or []]
    out: dict[str, str] = {}
    for i in range(0, len(ids), 500):
        # this store's rows, then (inside an isolation) normal okuro's read through
        for aid, r in by_ids(ids[i:i + 500], db, cols="a.id, a.meta").items():
            mid = model_of(store._row_to_dict(r))
            if mid:
                out[aid] = mid
    return out


_SUBTREE = ("WITH RECURSIVE sub(id) AS (SELECT ? UNION "
            "SELECT f.id FROM made_folders f JOIN sub ON f.parent_id = sub.id) SELECT id FROM sub")


def scope_sql(folder: Optional[str] = None, tries_of: Optional[str] = None, *,
              members: Any = None, run_members: Optional[list[str]] = None) -> tuple[str, list]:
    """Made's list condition over ``assets a``: in ``folder`` (its own
    results; :data:`DEEP` + id: with every folder below it), in no folder
    (:data:`NONE`), one run's results (:data:`RUN` + its key, over the whole
    store — ``run_members`` = its ids when the caller already has them), or
    one model's test results. ``members`` = the store that holds the folders
    when it is NOT the one queried — inside an isolation, its folders over
    normal okuro's results read through (made_scope): the membership is read
    there and the condition names ids.
    ``("", [])`` = no condition."""
    import json

    conds: list[str] = []
    params: list = []

    def ids(sql: str, args: tuple) -> str:
        return json.dumps([r["asset_id"] for r in members.fetchall(sql, args)])

    if folder and str(folder).startswith(RUN):
        from okuro.media.made_runs import member_ids

        conds.append("a.id IN (SELECT value FROM json_each(?))")
        params.append(json.dumps(run_members if run_members is not None
                                 else member_ids(str(folder)[len(RUN):])))
    elif folder == NONE:
        if members is None:
            conds.append("a.id NOT IN (SELECT asset_id FROM made_folder_items)")
        else:
            conds.append("a.id NOT IN (SELECT value FROM json_each(?))")
            params.append(ids("SELECT asset_id FROM made_folder_items", ()))
    elif folder and str(folder).startswith(DEEP):
        # the folder and every folder below it (owner 2026-11-04: a folder
        # that only holds folders shows all of their results)
        if members is None:
            conds.append(f"a.id IN (SELECT asset_id FROM made_folder_items WHERE folder_id IN ("
                         f"{_SUBTREE}))")
            params.append(str(folder)[len(DEEP):])
        else:
            conds.append("a.id IN (SELECT value FROM json_each(?))")
            params.append(ids(f"SELECT asset_id FROM made_folder_items WHERE folder_id IN ({_SUBTREE})",
                              (str(folder)[len(DEEP):],)))
    elif folder:
        if members is None:
            conds.append("a.id IN (SELECT asset_id FROM made_folder_items WHERE folder_id = ?)")
            params.append(str(folder))
        else:
            conds.append("a.id IN (SELECT value FROM json_each(?))")
            params.append(ids("SELECT asset_id FROM made_folder_items WHERE folder_id = ?",
                              (str(folder),)))
    if tries_of:
        conds.append(f"{_TEST} AND {_ENGINE} = ?")
        params.append(str(tries_of))
    return " AND ".join(conds), params


__all__ = ["DEEP", "FolderError", "MAX_NAME", "NONE", "RUN", "create", "delete", "ensure_path", "folder_of",
           "item_ids", "models_of", "move", "path_of", "put", "rename", "scope_sql", "subtree", "tree",
           "tries", "try_ids"]
