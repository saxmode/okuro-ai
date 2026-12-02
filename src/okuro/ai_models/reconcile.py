# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Reconcile model_discoveries against what is ON DISK, both ways, on
#          every store scan: a row whose release is here reads installed, a
#          row marked installed whose files are gone reads gone, and the
#          relation is recomputed AFTER the store walk instead of frozen at
#          scan time. Also the one-shot backfill (`okuro models reconcile`).
# index:
#   class ReadOnlyDB          (dry-run guard: any write raises)
#   def cached_manifest / def save_manifest   (model_release_* tables)
#   def reconcile             (the pass; dry_run computes the diff only)
#   def reconcile_one         (publish-time check for one fresh row)
#   def close_resolved_signals
# AGENT_HEADER_END -->
"""Discovery ↔ inventory reconciliation.

Before this, ``status='installed'`` was a ONE-WAY flag set by a pull or by an
name-identical lineage verdict and never re-checked (measured: 3 of 6
installed rows had no files left), and the relation to the inventory was
computed by the Monday 04:00 discovery scan, half an hour BEFORE the 04:30
store scan, and never again. Both are the same class — state derived once
from a moving target — and the fix is one pass that re-derives it from the
store scan's own output, every time that output changes.

Status vocabulary is unchanged (migration 084's CHECK): the user's words
``acknowledged`` / ``dismissed`` are never overwritten. The on-disk FACT lives
in ``install_state`` (migration 173): ``present`` | ``absent`` | ``gone``
(was installed, files are not here any more) | ``unknown`` (the source did
not answer and no local proof exists — absence is never claimed from
silence).
"""

from __future__ import annotations

import json
import logging
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Callable, Iterable, Optional

from . import identity as ID

log = logging.getLogger("okuro.ai_models.reconcile")

#: A repo's file list is re-fetched after this long. Releases add quants and
#: re-upload; a week matches the old discovery cadence and costs one HTTP call
#: per row per week.
MANIFEST_MAX_AGE_DAYS = 7


# --- dry-run guard ---------------------------------------------------------------


class ReadOnlyError(RuntimeError):
    pass


_READ_PREFIXES = ("select", "with", "pragma table_info", "pragma index_list",
                  "explain")


class ReadOnlyDB:
    """Wraps a DB handle; any statement that is not a read raises.

    The dry run is promised to be read-only against the LIVE store. A promise
    kept by care is one refactor away from broken; this makes a write in the
    dry-run path an exception instead of a silent change.
    """

    def __init__(self, inner):
        self._inner = inner

    def _check(self, sql: str) -> None:
        s = sql.lstrip().lower()
        if not s.startswith(_READ_PREFIXES):
            raise ReadOnlyError(f"dry run attempted a write: {sql.strip()[:80]}")

    def execute(self, sql: str, params: tuple = ()):
        self._check(sql)
        return self._inner.execute(sql, params)

    def fetchone(self, sql: str, params: tuple = ()):
        self._check(sql)
        return self._inner.fetchone(sql, params)

    def fetchall(self, sql: str, params: tuple = ()):
        self._check(sql)
        return self._inner.fetchall(sql, params)

    def executemany(self, sql: str, params_list):
        raise ReadOnlyError("dry run attempted executemany")

    @contextmanager
    def write(self):
        raise ReadOnlyError("dry run attempted a write transaction")
        yield  # pragma: no cover

    transaction = write

    def __getattr__(self, name):
        if name in ("migrate", "conn"):
            raise ReadOnlyError(f"dry run attempted db.{name}")
        return getattr(self._inner, name)


@contextmanager
def read_only_db():
    """Route EVERY ``get_db()`` caller through the guard for the duration —
    lineage, fitting and suggest helpers reach the handle themselves."""
    import okuro.db as okuro_db

    inner = okuro_db.get_db()
    guarded = ReadOnlyDB(inner)
    prev = okuro_db._instance
    okuro_db._instance = guarded
    try:
        yield guarded
    finally:
        okuro_db._instance = prev


# --- schema presence ---------------------------------------------------------------


def _has_table(db, name: str) -> bool:
    try:
        return db.fetchone(
            "SELECT 1 AS x FROM sqlite_master WHERE type='table' AND name = ?",
            (name,)) is not None
    except Exception:  # noqa: BLE001
        return False


def _has_column(db, table: str, col: str) -> bool:
    try:
        return any(r["name"] == col for r in db.fetchall(f"PRAGMA table_info({table})"))
    except Exception:  # noqa: BLE001
        return False


# --- manifest cache (migration 173) ------------------------------------------------


def cached_manifest(db, catalog_id: str, *, max_age_days: int = MANIFEST_MAX_AGE_DAYS
                    ) -> Optional[ID.Manifest]:
    """A stored manifest younger than ``max_age_days``, or None."""
    row = db.fetchone(
        "SELECT catalog_id, source, ref, revision, ok, note, fetched_at "
        "FROM model_release_manifests WHERE catalog_id = ?", (catalog_id,))
    if row is None:
        return None
    try:
        at = datetime.fromisoformat(str(row["fetched_at"]).replace(" ", "T"))
        if at.tzinfo is None:
            at = at.replace(tzinfo=timezone.utc)
        if datetime.now(timezone.utc) - at > timedelta(days=max_age_days):
            return None
    except ValueError:
        return None
    m = ID.Manifest(catalog_id=catalog_id, source=row["source"], ref=row["ref"],
                    revision=row["revision"], ok=bool(row["ok"]), note=row["note"])
    for f in db.fetchall(
            "SELECT path, size_bytes, size_exact, sha256, role, file_identity "
            "FROM model_release_files WHERE catalog_id = ?", (catalog_id,)):
        m.files.append(ID.RemoteFile(path=f["path"], size=int(f["size_bytes"]),
                                     sha256=f["sha256"], role=f["role"],
                                     size_exact=bool(f["size_exact"]),
                                     identity=f["file_identity"]))
    return m


def save_manifest(db, m: ID.Manifest) -> None:
    """Replace one release's stored manifest (files only when the fetch worked:
    a failed fetch must not erase the last good file list)."""
    with db.write() as conn:
        conn.execute(
            "INSERT INTO model_release_manifests (catalog_id, source, ref, revision, "
            "ok, note, files, fetched_at) VALUES (?, ?, ?, ?, ?, ?, ?, datetime('now')) "
            "ON CONFLICT(catalog_id) DO UPDATE SET source=excluded.source, "
            "ref=excluded.ref, revision=excluded.revision, ok=excluded.ok, "
            "note=excluded.note, files=excluded.files, fetched_at=excluded.fetched_at",
            (m.catalog_id, m.source, m.ref, m.revision, 1 if m.ok else 0, m.note,
             len(m.files)))
        if m.ok:
            conn.execute("DELETE FROM model_release_files WHERE catalog_id = ?",
                         (m.catalog_id,))
            conn.executemany(
                "INSERT INTO model_release_files (catalog_id, path, size_bytes, "
                "size_exact, sha256, role, file_identity) VALUES (?, ?, ?, ?, ?, ?, ?)",
                [(m.catalog_id, f.path, f.size, 1 if f.size_exact else 0, f.sha256,
                  f.role, f.identity) for f in m.files])


# --- the pass ----------------------------------------------------------------------

_ROW_COLS = ("catalog_id", "display_name", "modality", "status", "relation",
             "relation_target", "relation_confidence", "interesting",
             "interesting_why", "evidence", "category")
_STATE_COLS = ("install_state", "install_unit", "install_evidence")


def _rows(db, catalog_ids: Optional[Iterable[str]], with_state: bool) -> list[dict]:
    cols = list(_ROW_COLS) + (list(_STATE_COLS) if with_state else [])
    sql = f"SELECT {', '.join(cols)} FROM model_discoveries"
    params: tuple = ()
    ids = list(catalog_ids or [])
    if ids:
        sql += f" WHERE catalog_id IN ({', '.join('?' for _ in ids)})"
        params = tuple(ids)
    out = []
    for r in db.fetchall(sql + " ORDER BY catalog_id", params):
        d = dict(r)
        for c in _STATE_COLS:
            d.setdefault(c, None)
        out.append(d)
    return out


def _evidence(row: dict) -> dict:
    raw = row.get("evidence")
    if isinstance(raw, dict):
        return raw
    try:
        return json.loads(raw or "{}") or {}
    except (ValueError, TypeError):
        return {}


def _family_of(name: str) -> Optional[str]:
    try:
        from .lineage import parse

        return parse(name).family
    except Exception:  # noqa: BLE001
        return None


def _relation(row: dict, relate_fn: Optional[Callable]) -> dict:
    """The lineage relation recomputed NOW, against present units only."""
    from .suggest import _relation_for

    entry = SimpleNamespace(display_name=row.get("display_name") or row["catalog_id"],
                            catalog_id=row["catalog_id"],
                            modality=row.get("modality") or None)
    return _relation_for(entry, relate_fn=relate_fn)


def _judge(row: dict, rel: dict, installed: dict) -> tuple[Optional[bool], Optional[str]]:
    """Keep the stored `interesting` verdict of a row that is NOT on disk.

    Reconcile decides where a model is; whether it is interesting is the one
    judgement's (``judgement.judge_discoveries``), which runs right after it
    in the store scan and at the end of the daily discovery run. A row found
    ON disk is set not-interesting by :func:`_next_state` itself."""
    return row.get("interesting"), row.get("interesting_why")


def reconcile(*, dry_run: bool = False, network: bool = True,
              catalog_ids: Optional[Iterable[str]] = None,
              close_signals: bool = True,
              index: Optional[ID.LocalIndex] = None,
              index_stores: Optional[Iterable[str]] = None,
              manifest_fn: Optional[Callable[[str], Optional[ID.Manifest]]] = None,
              remote_identity_fn: Optional[Callable] = None,
              relate_fn: Optional[Callable] = None,
              installed: Optional[dict] = None,
              max_age_days: int = MANIFEST_MAX_AGE_DAYS) -> dict:
    """Re-derive install state, status and relation for discovery rows.

    ``dry_run`` reads only (every ``get_db()`` caller is guarded) and walks the
    present units instead of reading the file index, so it runs against a DB
    that has not had migration 173 yet. ``index_stores`` refreshes the
    persisted file index for those stores first (the store scan passes the
    stores it just walked). Returns a summary plus one ``diff`` entry per row
    whose state changed.
    """
    if dry_run:
        with read_only_db() as db:
            return _reconcile(db, dry_run=True, network=network,
                              catalog_ids=catalog_ids, close_signals=close_signals,
                              index=index, index_stores=None,
                              manifest_fn=manifest_fn,
                              remote_identity_fn=remote_identity_fn,
                              relate_fn=relate_fn, installed=installed,
                              max_age_days=max_age_days)
    from okuro.db import get_db

    return _reconcile(get_db(), dry_run=False, network=network,
                      catalog_ids=catalog_ids, close_signals=close_signals,
                      index=index, index_stores=index_stores,
                      manifest_fn=manifest_fn, remote_identity_fn=remote_identity_fn,
                      relate_fn=relate_fn, installed=installed,
                      max_age_days=max_age_days)


def _reconcile(db, *, dry_run, network, catalog_ids, close_signals, index,
               index_stores, manifest_fn, remote_identity_fn, relate_fn, installed,
               max_age_days) -> dict:
    schema = _has_table(db, "model_unit_files") and \
        _has_column(db, "model_discoveries", "install_state")
    if not dry_run and not schema:
        return {"status": "skipped",
                "reason": "migration 173 not applied — run `okuro migrate`"}

    if not dry_run and index_stores:
        for s in index_stores:
            try:
                ID.index_store_files(s, db=db)
            except Exception as exc:  # one store must not stop the pass
                log.warning("file index for %s failed: %s", s, exc)

    if index is None:
        if dry_run or not schema:
            index = ID.build_local_index(ID._present_units(db))
        else:
            index = ID.load_local_index(db)

    if installed is None:
        from .suggest import installed_by_modality

        installed = installed_by_modality()

    rows = _rows(db, catalog_ids, with_state=schema)
    diff: list[dict] = []
    counts = {"rows": len(rows), "present": 0, "absent": 0, "gone": 0,
              "unknown": 0, "status_changed": 0, "manifests_fetched": 0,
              "range_reads": 0}

    for row in rows:
        cid = row["catalog_id"]
        manifest = _manifest_for(db, cid, dry_run=dry_run, schema=schema,
                                 network=network, manifest_fn=manifest_fn,
                                 max_age_days=max_age_days, counts=counts)

        def _remote(rf, _m=manifest):
            from .sources import adapter

            a = adapter(_m.source) if _m is not None else None
            # only a source that publishes exact sizes + hashes is Range-read
            if not network or a is None or not a.partial_identity:
                return None
            fn = remote_identity_fn or (lambda _ref, f, _rev, _a=a: _a.remote_identity(_m, f))
            counts["range_reads"] += 1
            rid = fn(_m.ref, rf, _m.revision)
            if rid and not dry_run and schema:
                db.execute("UPDATE model_release_files SET file_identity = ? "
                           "WHERE catalog_id = ? AND path = ?", (rid, cid, rf.path))
            return rid

        def _local(lf):
            lid = ID.file_identity(lf.real_path) if lf.real_path else None
            if lid and not dry_run and schema:
                db.execute("UPDATE model_unit_files SET file_identity = ? "
                           "WHERE unit_id = ? AND rel_file = ?",
                           (lid, lf.unit_id, lf.rel_file))
            return lid

        release = ID._release_name(cid, row.get("display_name"))
        verdict = ID.match_release(cid, row.get("display_name"), manifest, index,
                                   remote_identity=_remote if network else None,
                                   local_identity=_local,
                                   family=_family_of(release))
        after = _next_state(row, verdict, relate_fn=relate_fn, installed=installed)
        counts[after["install_state"]] = counts.get(after["install_state"], 0) + 1
        before = {k: row.get(k) for k in ("status", "install_state", "relation",
                                          "relation_target", "interesting")}
        changed = {k: (before[k], after[k]) for k in before
                   if _norm(before[k]) != _norm(after[k])}
        if after["status"] != row.get("status"):
            counts["status_changed"] += 1
        if changed:
            diff.append({"catalog_id": cid, "changed": changed,
                         "evidence": verdict.evidence, "rung": verdict.rung,
                         "unit": verdict.unit_id})
        if not dry_run:
            db.execute(
                "UPDATE model_discoveries SET status = ?, install_state = ?, "
                "install_unit = ?, install_evidence = ?, "
                "install_checked_at = datetime('now'), relation = ?, "
                "relation_target = ?, relation_confidence = ?, interesting = ?, "
                "interesting_why = ? WHERE catalog_id = ?",
                (after["status"], after["install_state"], verdict.unit_id,
                 json.dumps(verdict.to_dict())[:4000], after["relation"],
                 after["relation_target"], after["relation_confidence"],
                 after["interesting"], after["interesting_why"], cid))

    signals = close_resolved_signals(db, dry_run=dry_run,
                                     planned={d["catalog_id"]: d["changed"]["status"][1]
                                              for d in diff if "status" in d["changed"]}
                                     ) if close_signals else {"closed": 0, "ids": []}
    return {"status": "ok", "dry_run": dry_run, **counts,
            "signals_closed": signals["closed"], "signal_ids": signals["ids"],
            "diff": diff}


def _norm(v: Any) -> Any:
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, float):
        return round(v, 3)
    return v


def _manifest_for(db, cid: str, *, dry_run, schema, network, manifest_fn,
                  max_age_days, counts) -> Optional[ID.Manifest]:
    if schema:
        try:
            m = cached_manifest(db, cid, max_age_days=max_age_days)
            if m is not None:
                return m
        except Exception:  # noqa: BLE001 — a bad cache row is a miss
            pass
    if not network and manifest_fn is None:
        return None
    try:
        m = (manifest_fn or ID.fetch_manifest)(cid)
    except Exception as exc:  # noqa: BLE001 — the source is best-effort
        log.debug("manifest for %s failed: %s", cid, exc)
        return None
    if m is None:
        return None
    counts["manifests_fetched"] += 1
    if not dry_run and schema:
        try:
            save_manifest(db, m)
        except Exception as exc:  # noqa: BLE001
            log.warning("manifest cache write for %s failed: %s", cid, exc)
    return m


def _next_state(row: dict, v: ID.Verdict, *, relate_fn, installed) -> dict:
    """Status / install_state / relation / interesting after this verdict.

    | verdict | status before        | status after   | install_state |
    | present | new                  | installed      | present       |
    | present | acknowledged/...     | unchanged      | present       |
    | absent  | installed            | acknowledged   | gone          |
    | absent  | was present/gone     | unchanged      | gone          |
    | absent  | otherwise            | unchanged      | absent        |
    | unknown | any                  | unchanged      | unknown       |
    """
    status = row.get("status") or "new"
    prev = row.get("install_state")
    out = {"status": status}
    if v.state == "present":
        out.update(install_state="present",
                   status="installed" if status == "new" else status,
                   relation="identical", relation_target=v.unit_id,
                   relation_confidence=v.confidence, interesting=0,
                   interesting_why=f"already on disk — {v.evidence}"[:400])
        return out
    if v.state == "absent":
        was_here = status == "installed" or prev in ("present", "gone")
        out["install_state"] = "gone" if was_here else "absent"
        if status == "installed":
            # The user's words stay theirs; "installed" was OKURO's word, and it
            # is no longer true. acknowledged = known, not new, not on disk.
            out["status"] = "acknowledged"
    else:
        out["install_state"] = "unknown"
    rel = _relation(row, relate_fn)
    out["relation"] = rel.get("relation")
    out["relation_target"] = rel.get("relation_target")
    out["relation_confidence"] = rel.get("relation_confidence")
    out["interesting"], out["interesting_why"] = _judge(row, rel, installed)
    if out["install_state"] == "gone":
        out["interesting_why"] = ("was installed, files are gone — "
                                  + (out["interesting_why"] or ""))[:400]
    return out


# --- signals -------------------------------------------------------------------------


def close_resolved_signals(db, *, dry_run: bool = False,
                           planned: Optional[dict] = None) -> dict:
    """Expire open model signals whose discovery row now reads installed or
    dismissed — the same rule the proactive revalidator applies
    (``sense.proactive.engine._model_suggestion_resolved``), run now rather
    than at its next sweep. ``planned`` overlays the statuses a dry run would
    have written. 'expired', not 'discarded': the condition lapsed; the user's
    disposition vocabulary stays theirs.
    """
    from okuro.sense.signals import producer_id

    planned = planned or {}
    try:
        open_rows = db.fetchall(
            "SELECT id, source_ref, evidence FROM signals WHERE status = 'open' "
            "AND source = 'proactive'")
    except Exception:  # noqa: BLE001 — no signals table: nothing to close
        return {"closed": 0, "ids": []}
    ids: list[str] = []
    for r in open_rows:
        try:
            ev = json.loads(r["evidence"] or "{}") if isinstance(r["evidence"], str) \
                else (r["evidence"] or {})
        except (ValueError, TypeError):
            ev = {}
        if producer_id(r["source_ref"], ev) != "model_suggest":
            continue
        cid = ev.get("catalog_id") or r["source_ref"]
        if not cid:
            continue
        status = planned.get(cid)
        if status is None:
            row = db.fetchone("SELECT status FROM model_discoveries WHERE catalog_id = ?",
                              (cid,))
            status = row["status"] if row else None
        if status in ("installed", "dismissed"):
            ids.append(r["id"])
    if not dry_run:
        for sid in ids:
            db.execute("UPDATE signals SET status = 'expired' WHERE id = ? "
                       "AND status = 'open'", (sid,))
    return {"closed": len(ids), "ids": ids}


def reconcile_one(catalog_id: str, **kw) -> Optional[str]:
    """Install state of ONE freshly published row (publish-time check).

    Never raises: a publish must not fail because a source did not answer.
    Returns the install_state, or None when the pass could not run.
    """
    try:
        res = reconcile(catalog_ids=[catalog_id], close_signals=False, **kw)
    except Exception as exc:  # noqa: BLE001
        log.debug("reconcile_one(%s) failed: %s", catalog_id, exc)
        return None
    if res.get("status") != "ok":
        return None
    try:
        from okuro.db import get_db

        row = get_db().fetchone(
            "SELECT install_state FROM model_discoveries WHERE catalog_id = ?",
            (catalog_id,))
        return row["install_state"] if row else None
    except Exception:  # noqa: BLE001
        return None


__all__ = [
    "MANIFEST_MAX_AGE_DAYS",
    "ReadOnlyDB",
    "ReadOnlyError",
    "cached_manifest",
    "close_resolved_signals",
    "read_only_db",
    "reconcile",
    "reconcile_one",
    "save_manifest",
]
