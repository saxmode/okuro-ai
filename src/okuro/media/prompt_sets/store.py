# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Prompt CRUD on okuro.db (table prompt_sets, migration 216) and the
#          read of list items the rules need (table prompt_lists). The Module
#          is checked against the `modules` table through the one Module
#          accessor (ai_models.recipes.get_module) — the same check for every
#          Module kind, with no Module named here.
# index:
#   class PromptRefused  a Prompt the store will not keep (unknown Module, quality)
#   def create · get · all_prompts · replace · delete  (model chips: + `engines`,
#                        the models a Prompt's chips name — NULL = okuro's one pin;
#                        Prompt persistence: + `drafts`, the draft lists kept WITH
#                        the Prompt, never in prompt_lists; all_prompts(limit=N)
#                        = the N most recently changed, for "Recent prompts")
#   def list_items       {list id: items} for the ids that exist in prompt_lists
# AGENT_HEADER_END -->
"""Stored Prompts. One row per Prompt; ``layout`` is kept but never interpreted."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Iterable, Optional

from okuro.media.prompt_sets.model import Prompt, PromptList


class PromptRefused(ValueError):
    """A Prompt the store will not keep, with the reason in plain words."""


def _db(db=None):
    if db is not None:
        return db
    from okuro.extensions.isolation import scoped_db

    return scoped_db()


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def _loads(value, default):
    if value in (None, ""):
        return default
    return json.loads(value)


def _check_module(prompt: Prompt, db) -> None:
    """The Module exists; the quality is one the Module declares."""
    if prompt.module is None:
        return
    from okuro.ai_models import recipes as R

    module = R.get_module(prompt.module, db=db)
    if module is None:
        raise PromptRefused(f"there is no Module “{prompt.module}”")
    if prompt.quality is None:
        return
    choices = ((module.get("user_params") or {}).get("quality") or {}).get("values") or []
    if prompt.quality not in choices:
        raise PromptRefused(f"the Module “{prompt.module}” has no quality “{prompt.quality}”"
                            f" (it has {choices})")


def _columns(prompt: Prompt) -> tuple:
    d = prompt.model_dump(mode="json")
    segments = [seg.model_dump(mode="json", exclude_none=True) for seg in prompt.segments]
    return (d["name"], d["module"], d["quality"], d["pick_seed"], _json(segments),
            _json(d["sets"]), _json(d["exclusions"]), _json(d["layout"]),
            _json(d["engines"]) if d.get("engines") else None)


def _drafts(drafts: Iterable[PromptList]) -> Optional[str]:
    """The draft lists as stored: JSON [{id, name, items}], NULL when none."""
    kept = [dl.model_dump(mode="json") for dl in drafts]
    return _json(kept) if kept else None


def _from_row(row) -> dict:
    r = dict(row)
    return {"id": r["id"], "name": r["name"], "module": r["module"], "quality": r["quality"],
            "pick_seed": r["pick_seed"], "segments": _loads(r["segments"], []),
            "sets": _loads(r["sets"], []), "exclusions": _loads(r["exclusions"], []),
            "layout": _loads(r["layout"], {}), "engines": _loads(r.get("engines"), None),
            "drafts": _loads(r.get("drafts"), []),
            "created_at": r["created_at"], "updated_at": r["updated_at"]}


def create(prompt: Prompt, *, drafts: Iterable[PromptList] = (), db=None) -> dict:
    """Keep a new Prompt (and its draft lists); returns it as stored (with its id)."""
    d = _db(db)
    _check_module(prompt, d)
    prompt_id = uuid.uuid4().hex
    now = _now()
    d.execute(
        "INSERT INTO prompt_sets (id, name, module, quality, pick_seed, segments, sets,"
        " exclusions, layout, engines, drafts, created_at, updated_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (prompt_id, *_columns(prompt), _drafts(drafts), now, now))
    return get(prompt_id, db=d)


def get(prompt_id: str, *, db=None) -> Optional[dict]:
    row = _db(db).fetchone("SELECT * FROM prompt_sets WHERE id = ?", (prompt_id,))
    return _from_row(row) if row else None


def all_prompts(*, limit: Optional[int] = None, db=None) -> list[dict]:
    """Every stored Prompt, the most recently changed first; ``limit`` = only
    the first N of them ("Recent prompts")."""
    sql = "SELECT * FROM prompt_sets ORDER BY updated_at DESC, id"
    args: tuple = ()
    if limit is not None:
        sql += " LIMIT ?"
        args = (int(limit),)
    return [_from_row(r) for r in _db(db).fetchall(sql, args)]


def replace(prompt_id: str, prompt: Prompt, *, drafts: Iterable[PromptList] = (),
            db=None) -> Optional[dict]:
    """Replace a stored Prompt (and its draft lists) as a whole; None when
    there is no such Prompt."""
    d = _db(db)
    _check_module(prompt, d)
    cur = d.execute(
        "UPDATE prompt_sets SET name = ?, module = ?, quality = ?, pick_seed = ?, segments = ?,"
        " sets = ?, exclusions = ?, layout = ?, engines = ?, drafts = ?, updated_at = ?"
        " WHERE id = ?",
        (*_columns(prompt), _drafts(drafts), _now(), prompt_id))
    if not cur.rowcount:
        return None
    return get(prompt_id, db=d)


def delete(prompt_id: str, *, db=None) -> bool:
    """Remove a stored Prompt. Its runs keep their frozen copy (prompt_set_id → NULL)."""
    cur = _db(db).execute("DELETE FROM prompt_sets WHERE id = ?", (prompt_id,))
    return bool(cur.rowcount)


def outside(d):
    """okuro.db when ``d`` is an isolation's store, else None. Inside an isolated
    scope the person's lists from normal okuro are usable too (owner, 2026-11-01:
    the lists are usable inside an isolation as well): read through, never written."""
    from okuro.extensions.isolation import is_store

    if not is_store(d):
        return None
    from okuro.db import get_db

    return get_db()


def list_rows(list_ids: Iterable[str], *, db=None) -> list[dict]:
    """The stored lists among ``list_ids``, by id — THE reader of list rows by id
    (items, names, origin, checks: every list a Prompt or a run reads). Inside an
    isolated scope a list the scope keeps no copy of is read from normal okuro
    (class fix 2026-11-01: readers that went to the table directly saw only the
    scope's own lists and called normal ones deleted)."""
    ids = sorted(set(list_ids))
    if not ids:
        return []
    d = _db(db)
    marks = ",".join("?" for _ in ids)
    rows = [dict(r) for r in d.fetchall(
        f"SELECT * FROM prompt_lists WHERE id IN ({marks}) ORDER BY id", tuple(ids))]
    outer = outside(d)
    missing = sorted(set(ids) - {r["id"] for r in rows})
    if outer is not None and missing:
        more = ",".join("?" for _ in missing)
        rows += [dict(r) for r in outer.fetchall(
            f"SELECT * FROM prompt_lists WHERE id IN ({more})", tuple(missing))]
        rows.sort(key=lambda r: r["id"])
    return rows


def list_items(list_ids: Iterable[str], *, db=None) -> dict[str, list[str]]:
    """{list id: items} for the ids that exist in the list library."""
    return {r["id"]: _loads(r["items"], []) for r in list_rows(list_ids, db=db)}
