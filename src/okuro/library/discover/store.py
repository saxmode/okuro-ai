# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Durable state of library discover (migration 202) — intents,
#   candidates, watches and file_sources rows. No network, no LLM here.
# index: intents: def save_intents | def list_intents | def get_intent | def patch_intent |
#        candidates: def upsert_candidate | def get_candidate | def find_candidate |
#        def list_candidates (status + tier filter) | def tier_counts | def quality_map |
#        def set_candidate_quality | def candidate_dois | def set_candidate_status | def mark_briefed |
#        OKURO_META (okuro-owned keys in extra_json: attach_hint, ingest, quality) |
#        def channel_of (intent channel work|interest) |
#        def known_identifiers | file_sources: def record_file_source | def file_source |
#        watches: def insert_watch | def list_watches | def get_watch | def delete_watch |
#        def finish_watch
# AGENT_HEADER_END -->
"""SQL for okuro.library.discover. Schema: migration 202_library_discover.sql."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

from okuro.db import get_db

#: candidate columns copied from a Candidate dict
_CAND_COLS = ("title", "year", "url", "pdf_url", "licence", "doi", "isbn", "kind",
              "language", "byte_size", "abstract")


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _j(v: Any) -> str:
    return json.dumps(v, default=str)


def _load(s: Optional[str], default: Any) -> Any:
    try:
        return json.loads(s) if s else default
    except (TypeError, ValueError):
        return default


# --- intents -------------------------------------------------------------------

#: an intent's channel: "work" when a gap-map need asked for it, else
#: "interest" (profile expertise, role shelves, the owner's thoughts, followed sources)
CHANNELS = ("work", "interest")


def channel_of(origin) -> str:
    return "work" if any(str(o).startswith("need:") for o in (origin or [])) else "interest"


def _intent_row(r: dict) -> dict:
    data = _load(r["json"], {})
    data.update({"id": r["id"], "project": r["project"], "edited": bool(r["edited"]),
                 "source_hash": r["source_hash"], "created_at": r["created_at"],
                 "updated_at": r["updated_at"]})
    data.setdefault("enabled", True)
    # derived on read, never stored: older rows get it too and it cannot drift from origin
    data["channel"] = channel_of(data.get("origin"))
    return data


def list_intents(project: str) -> list[dict]:
    rows = get_db().fetchall(
        "SELECT * FROM library_intents WHERE project = ? ORDER BY edited DESC, created_at, rowid",
        (project,))
    return [_intent_row(dict(r)) for r in rows]


def get_intent(intent_id: str) -> dict:
    r = get_db().fetchone("SELECT * FROM library_intents WHERE id = ?", (intent_id,))
    if not r:
        raise KeyError(f"unknown intent {intent_id}")
    return _intent_row(dict(r))


_INTENT_META = {"id", "project", "edited", "source_hash", "created_at", "updated_at"}


def save_intents(project: str, intents: list[dict], source_hash: str) -> list[dict]:
    """Replace the project's NOT-edited intents with ``intents``. Edited ones
    (the owner tuned them) are kept and re-stamped with the new hash."""
    db = get_db()
    ts = now()
    with db.write():
        db.execute("DELETE FROM library_intents WHERE project = ? AND edited = 0", (project,))
        db.execute("UPDATE library_intents SET source_hash = ? WHERE project = ?", (source_hash, project))
        for it in intents:
            body = {k: v for k, v in it.items() if k not in _INTENT_META}
            db.execute(
                "INSERT INTO library_intents (id, project, json, created_at, updated_at, source_hash, edited) "
                "VALUES (?,?,?,?,?,?,0)",
                (it.get("id") or uuid.uuid4().hex[:12], project, _j(body), ts, ts, source_hash))
    return list_intents(project)


def patch_intent(intent_id: str, patch: dict) -> dict:
    cur = get_intent(intent_id)
    body = {k: v for k, v in cur.items() if k not in _INTENT_META}
    body.update(patch)
    db = get_db()
    with db.write():
        db.execute("UPDATE library_intents SET json = ?, edited = 1, updated_at = ? WHERE id = ?",
                   (_j(body), now(), intent_id))
    return get_intent(intent_id)


# --- candidates ----------------------------------------------------------------

#: key inside library_candidates.extra_json that okuro owns — the connector's
#: extras sit beside it. {"attach_hint": {url, download_url, reason} | absent,
#: "ingest": {how, sha256, filename, bytes, at} | absent,
#: "quality": okuro.library.discover.quality record | absent}. A discover
#: re-run refreshes the connector extras and keeps this key (upsert_candidate);
#: a scored candidate carrying ``quality`` replaces the stored one.
OKURO_META = "_okuro"


def _cand_row(r: dict) -> dict:
    out = dict(r)
    out["authors"] = _load(out.get("authors"), [])
    out["subjects"] = _load(out.get("subjects"), [])
    extra = _load(out.pop("extra_json", None), {})
    meta = extra.pop(OKURO_META, None) or {}
    out["extra"] = extra
    # a refused download the owner can fetch in a browser and attach; only
    # while the candidate is failed — an ingest clears it
    out["attach_hint"] = meta.get("attach_hint") if out.get("status") == "failed" else None
    out["ingest"] = meta.get("ingest") if out.get("status") == "ingested" else None
    from okuro.library.discover.quality import base_tier

    q = meta.get("quality") or None
    out["quality"] = q
    out["tier"], out["tier_reason"] = ((q["tier"], q.get("tier_reason")) if q and q.get("tier")
                                       else base_tier(out.get("source")))
    sj = _load(out.pop("score_json", None), {})
    out["scores"] = sj.get("scores", {})
    out["why"] = sj.get("why", {})
    out["key"] = f"{out['source']}:{out['source_id']}"
    return out


def upsert_candidate(project: str, scored: dict) -> tuple[dict, bool]:
    """Insert or refresh one scored candidate. Returns ``(row, inserted)``.

    A refresh updates metadata, score and seen_at; it never touches status,
    file_id or briefed_at — the owner's decision and the watch's memory stay.
    """
    db = get_db()
    ts = now()
    score_json = _j({"scores": scored.get("scores", {}), "why": scored.get("why", {})})
    vals = [scored.get(c) for c in _CAND_COLS]
    with db.write():
        existing = db.fetchone(
            "SELECT id, extra_json FROM library_candidates WHERE project = ? AND source = ? AND source_id = ?",
            (project, scored["source"], scored["source_id"]))
        if existing:
            sets = ", ".join(f"{c} = ?" for c in _CAND_COLS)
            extra = dict(scored.get("extra") or {})
            kept = dict(_load(existing["extra_json"], {}).get(OKURO_META) or {})
            if scored.get("quality"):
                kept["quality"] = scored["quality"]
            if kept:
                extra[OKURO_META] = kept
            db.execute(
                f"UPDATE library_candidates SET {sets}, authors = ?, subjects = ?, extra_json = ?, "
                f"intent_id = ?, score = ?, score_json = ?, seen_at = ?, updated_at = ? WHERE id = ?",
                (*vals, _j(scored.get("authors") or []), _j(scored.get("subjects") or []),
                 _j(extra), scored.get("intent_id"), float(scored.get("score") or 0),
                 score_json, ts, ts, existing["id"]))
            cid, inserted = existing["id"], False
        else:
            cid = uuid.uuid4().hex[:12]
            extra = dict(scored.get("extra") or {})
            if scored.get("quality"):
                extra[OKURO_META] = {"quality": scored["quality"]}
            db.execute(
                f"INSERT INTO library_candidates (id, project, intent_id, source, source_id, "
                f"{', '.join(_CAND_COLS)}, authors, subjects, extra_json, score, score_json, "
                f"seen_at, updated_at) VALUES ({','.join('?' * (len(_CAND_COLS) + 12))})",
                (cid, project, scored.get("intent_id"), scored["source"], scored["source_id"], *vals,
                 _j(scored.get("authors") or []), _j(scored.get("subjects") or []),
                 _j(extra), float(scored.get("score") or 0), score_json, ts, ts))
            inserted = True
    return get_candidate(cid), inserted


def get_candidate(candidate_id: str) -> dict:
    r = get_db().fetchone("SELECT * FROM library_candidates WHERE id = ?", (candidate_id,))
    if not r:
        raise KeyError(f"unknown candidate {candidate_id}")
    return _cand_row(dict(r))


def find_candidate(candidate_ref: str, project: Optional[str]) -> dict:
    """By row id, or by ``source:source_id`` within ``project``."""
    try:
        return get_candidate(candidate_ref)
    except KeyError:
        pass
    if ":" in candidate_ref and project:
        source, sid = candidate_ref.split(":", 1)
        r = get_db().fetchone(
            "SELECT * FROM library_candidates WHERE project = ? AND source = ? AND source_id = ?",
            (project, source, sid))
        if r:
            return _cand_row(dict(r))
    raise KeyError(f"unknown candidate {candidate_ref}")


def _tier_sql() -> str:
    """SQL for a candidate's tier: the stored quality's, else the tier its
    source has without a lookup (quality.base_tier)."""
    from okuro.library.discover.quality import LISTING_REVIEWED, PREPRINT_SOURCES

    listing = ",".join(f"'{s}'" for s in sorted(LISTING_REVIEWED))
    preprint = ",".join(f"'{s}'" for s in sorted(PREPRINT_SOURCES))
    return ("COALESCE(json_extract(extra_json, '$._okuro.quality.tier'), "
            f"CASE WHEN source IN ({listing}) THEN 'reviewed' "
            f"WHEN source IN ({preprint}) THEN 'preprint' ELSE 'unknown' END)")


def list_candidates(project: str, status: Optional[str] = None, limit: int = 200,
                    tiers: Optional[list[str]] = None) -> list[dict]:
    """``tiers`` None = every tier (retracted included); else only those."""
    sql = "SELECT * FROM library_candidates WHERE project = ?"
    params: list = [project]
    if status:
        sql += " AND status = ?"
        params.append(status)
    if tiers is not None:
        if not tiers:
            return []
        sql += f" AND {_tier_sql()} IN ({','.join('?' * len(tiers))})"
        params += list(tiers)
    sql += (" ORDER BY CASE status WHEN 'new' THEN 0 WHEN 'failed' THEN 1 WHEN 'ingested' THEN 2 "
            "ELSE 3 END, score DESC, seen_at DESC LIMIT ?")
    params.append(int(limit))
    return [_cand_row(dict(r)) for r in get_db().fetchall(sql, tuple(params))]


def tier_counts(project: str, status: Optional[str] = None) -> dict[str, int]:
    """{reviewed, unknown, preprint, retracted} counts for a project (one status or all)."""
    from okuro.library.discover.quality import TIERS

    sql = f"SELECT {_tier_sql()} AS tier, COUNT(*) AS n FROM library_candidates WHERE project = ?"
    params: list = [project]
    if status:
        sql += " AND status = ?"
        params.append(status)
    out = dict.fromkeys(TIERS, 0)
    for r in get_db().fetchall(sql + " GROUP BY 1", tuple(params)):
        out[r["tier"]] = out.get(r["tier"], 0) + int(r["n"])
    return out


def quality_map(project: str) -> dict[str, dict]:
    """{"source:source_id": stored quality} — enrichment reuses fresh ones."""
    out: dict[str, dict] = {}
    for r in get_db().fetchall(
            "SELECT source, source_id, json_extract(extra_json, '$._okuro.quality') AS q "
            "FROM library_candidates WHERE project = ? AND q IS NOT NULL", (project,)):
        q = _load(r["q"], None)
        if isinstance(q, dict):
            out[f"{r['source']}:{r['source_id']}"] = q
    return out


def candidate_dois(project: str, *, exclude_source: Optional[str] = None) -> set[str]:
    """Lower-cased DOIs of this project's stored candidates (dedup of the
    openalex connector against the other sources)."""
    sql = "SELECT doi FROM library_candidates WHERE project = ? AND doi IS NOT NULL AND doi != ''"
    params: list = [project]
    if exclude_source:
        sql += " AND source != ?"
        params.append(exclude_source)
    from okuro.library.discover.openalex import norm_doi

    return {d for d in (norm_doi(r["doi"]) for r in get_db().fetchall(sql, tuple(params))) if d}


def set_candidate_quality(candidate_id: str, quality: dict, *, score: Optional[float] = None,
                          scores: Optional[dict] = None, why: Optional[dict] = None) -> dict:
    """Store an enrichment result (and the rescored authority) on one row —
    status, file_id and the other okuro meta stay as they are."""
    db = get_db()
    with db.write():
        r = db.fetchone("SELECT extra_json, score_json FROM library_candidates WHERE id = ?", (candidate_id,))
        if not r:
            raise KeyError(f"unknown candidate {candidate_id}")
        extra = _load(r["extra_json"], {})
        own = dict(extra.get(OKURO_META) or {})
        own["quality"] = quality
        extra[OKURO_META] = own
        sj = _load(r["score_json"], {})
        if scores is not None:
            sj["scores"] = scores
        if why is not None:
            sj["why"] = why
        db.execute("UPDATE library_candidates SET extra_json = ?, score_json = ?, "
                   "score = COALESCE(?, score), updated_at = ? WHERE id = ?",
                   (_j(extra), _j(sj), score, now(), candidate_id))
    return get_candidate(candidate_id)


def set_candidate_status(candidate_id: str, status: str, *, file_id: Optional[str] = None,
                         error: Optional[str] = None, meta: Optional[dict] = None) -> dict:
    """``meta`` merges into the okuro-owned part of extra_json (OKURO_META);
    a key set to None is removed."""
    db = get_db()
    with db.write():
        db.execute(
            "UPDATE library_candidates SET status = ?, file_id = COALESCE(?, file_id), error = ?, "
            "updated_at = ? WHERE id = ?", (status, file_id, error, now(), candidate_id))
        if meta:
            r = db.fetchone("SELECT extra_json FROM library_candidates WHERE id = ?", (candidate_id,))
            extra = _load(r["extra_json"] if r else None, {})
            own = dict(extra.get(OKURO_META) or {})
            for k, v in meta.items():
                if v is None:
                    own.pop(k, None)
                else:
                    own[k] = v
            if own:
                extra[OKURO_META] = own
            else:
                extra.pop(OKURO_META, None)
            db.execute("UPDATE library_candidates SET extra_json = ? WHERE id = ?", (_j(extra), candidate_id))
    return get_candidate(candidate_id)


def mark_briefed(candidate_ids: Iterable[str]) -> None:
    ids = list(candidate_ids)
    if not ids:
        return
    db = get_db()
    ts = now()
    with db.write():
        db.conn.executemany("UPDATE library_candidates SET briefed_at = ? WHERE id = ?",
                            [(ts, i) for i in ids])


def known_identifiers(project: str) -> dict[str, dict]:
    """Identifiers of works already in the library → {"title", "file_id"}.

    Keys are ``doi:<lower>``, ``isbn:<digits>``, ``url:<url>`` and
    ``ref:<source>:<source_id>`` from file_sources (any project — a book is a
    book), plus every candidate of this project already ingested.
    """
    db = get_db()
    out: dict[str, dict] = {}
    rows = db.fetchall(
        "SELECT fs.file_id, fs.source, fs.source_id, fs.url, fs.doi, fs.isbn, f.title "
        "FROM file_sources fs JOIN files f ON f.id = fs.file_id")
    rows += db.fetchall(
        "SELECT file_id, source, source_id, url, doi, isbn, title FROM library_candidates "
        "WHERE project = ? AND status = 'ingested'", (project,))
    for r in rows:
        hit = {"title": r["title"], "file_id": r["file_id"]}
        for k in identifier_keys(r):
            out.setdefault(k, hit)
    return out


def identifier_keys(c: dict) -> list[str]:
    keys = []
    if c.get("doi"):
        keys.append("doi:" + str(c["doi"]).strip().lower())
    if c.get("isbn"):
        digits = "".join(ch for ch in str(c["isbn"]) if ch.isdigit() or ch in "xX")
        if digits:
            keys.append("isbn:" + digits.upper())
    if c.get("url"):
        keys.append("url:" + str(c["url"]).strip().rstrip("/"))
    if c.get("source") and c.get("source_id"):
        keys.append(f"ref:{c['source']}:{c['source_id']}")
    return keys


# --- file_sources ---------------------------------------------------------------

def record_file_source(file_id: str, cand: dict) -> None:
    db = get_db()
    with db.write():
        db.execute(
            "INSERT OR IGNORE INTO file_sources (file_id, source, source_id, url, licence, doi, isbn, "
            "authors, year, fetched_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (file_id, cand["source"], cand["source_id"], cand.get("url"), cand.get("licence"),
             cand.get("doi"), cand.get("isbn"), _j(cand.get("authors") or []), cand.get("year"), now()))


def file_source(file_id: str, *, db=None) -> Optional[dict]:
    """The provenance row of one file, or None (also when the table is absent).

    Adds ``how`` — "fetch" (okuro downloaded it) or "attach" (the owner
    downloaded it and dropped it on the candidate), read from the candidate
    that ingested it; "fetch" for rows from before the attach route — and
    ``licence_source`` "candidate": the licence is the catalogue's record for
    the candidate, never read from the bytes.
    """
    db = db or get_db()
    try:
        r = db.fetchone("SELECT * FROM file_sources WHERE file_id = ?", (file_id,))
    except Exception:  # noqa: BLE001 — table absent before migration 202
        return None
    if not r:
        return None
    out = dict(r)
    out["authors"] = _load(out.get("authors"), [])
    c = db.fetchone("SELECT extra_json FROM library_candidates WHERE file_id = ? AND source = ? "
                    "AND source_id = ? ORDER BY updated_at DESC LIMIT 1",
                    (file_id, out["source"], out["source_id"]))
    ingest = (_load(c["extra_json"], {}).get(OKURO_META) or {}).get("ingest") if c else None
    out["how"] = (ingest or {}).get("how") or "fetch"
    out["licence_source"] = "candidate"
    return out


# --- watches ----------------------------------------------------------------------

def _watch_row(r: dict) -> dict:
    out = dict(r)
    out["sources"] = _load(out.pop("sources_json", None), None)
    out["last_summary"] = _load(out.pop("last_summary_json", None), None)
    out["enabled"] = bool(out["enabled"])
    return out


def insert_watch(project: str, cron: str, mode: str, sources: Optional[list[str]],
                 max_items: int, max_mb: int) -> dict:
    wid = uuid.uuid4().hex[:12]
    db = get_db()
    with db.write():
        db.execute(
            "INSERT INTO library_watches (id, project, cron, mode, sources_json, max_items, max_mb, "
            "created_at) VALUES (?,?,?,?,?,?,?,?)",
            (wid, project, cron, mode, _j(sources) if sources else None, int(max_items), int(max_mb), now()))
    return get_watch(wid)


def get_watch(watch_id: str) -> dict:
    r = get_db().fetchone("SELECT * FROM library_watches WHERE id = ?", (watch_id,))
    if not r:
        raise KeyError(f"unknown watch {watch_id}")
    return _watch_row(dict(r))


def list_watches(project: Optional[str] = None, *, enabled_only: bool = False) -> list[dict]:
    sql = "SELECT * FROM library_watches WHERE 1=1"
    params: list = []
    if project:
        sql += " AND project = ?"
        params.append(project)
    if enabled_only:
        sql += " AND enabled = 1"
    sql += " ORDER BY created_at, rowid"
    return [_watch_row(dict(r)) for r in get_db().fetchall(sql, tuple(params))]


def delete_watch(watch_id: str) -> bool:
    db = get_db()
    get_watch(watch_id)
    with db.write():
        db.execute("DELETE FROM library_watches WHERE id = ?", (watch_id,))
    return True


def finish_watch(watch_id: str, summary: dict, *, at: Optional[str] = None) -> dict:
    db = get_db()
    with db.write():
        db.execute("UPDATE library_watches SET last_run_at = ?, last_summary_json = ? WHERE id = ?",
                   (at or now(), _j(summary), watch_id))
    return get_watch(watch_id)
