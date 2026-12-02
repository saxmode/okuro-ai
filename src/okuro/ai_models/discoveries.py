# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Durable store for the weekly model-scan's fit-gated candidates —
#          the LIST backing the /models "Discover" tab. The scan files each
#          pick as a proactive signal (notify); here it also lands as a
#          durable row so it stays browsable after the notification is
#          dismissed. Signal = notify channel; this table = the list.
# index:
#   def upsert_discovery      (scan writes a candidate; status preserved on re-seen)
#   def list_discoveries      (default list for the Discover tab; optional query filter)
#   def set_status            (acknowledge / install / dismiss)
#   def mark_installed        (called when a pull completes)
#   def reclassify_discoveries (D2d: re-derive modes of stored HF rows from
#                               their stored evidence after a classifier fix)
# AGENT_HEADER_END -->
"""Durable ``model_discoveries`` store (see migration 084).

Kept out of ``suggest.py`` so the scan orchestration stays pure/testable and
the persistence layer has one home. All writes are single-statement DML, which
autocommits under the sqlite backend's ``isolation_level=None``.
"""

from __future__ import annotations

import json
from typing import Any, Optional

_VALID_STATUS = ("new", "acknowledged", "installed", "dismissed")

# Columns returned to the API/UI, in a stable order.
_COLS = (
    "catalog_id", "display_name", "modality", "min_vram_gb", "fit_gpu",
    "score", "rationale", "use_case", "caveats", "source_url", "researched",
    "commercial_status", "commercial_allowed", "license_id",
    "status", "first_seen_at", "last_seen_at",
    # migration 152 — what LINE this is and how it relates to what is installed
    "family", "version", "params_total_b", "params_active_b", "quant",
    "variant_tags", "relation", "relation_target", "relation_confidence",
    # migration 153 — which wanted bucket, and is it worth a look
    "category", "interesting", "interesting_why",
    # migration 172 — what the source said it does, and the modes derived
    "pipeline_tag", "base_model", "modes", "mode_rung",
)

#: Columns migration 172 added. Written on insert; on refresh a NULL (a
#: writer that did not classify) never erases an earlier classification.
_MODE_COLS = (
    "pipeline_tag", "source_tags", "base_model", "modes", "mode_claims",
    "mode_rung",
)

#: Migration 173 — the reconciled on-disk fact. Read only when the column
#: exists, so this module keeps working against a store that predates it.
_INSTALL_COLS = ("install_state", "install_unit", "install_checked_at")

#: Migration 178 — the chains a candidate unlocks (okuro.ai_models.chains).
#: Read only when the column exists, like _INSTALL_COLS.
_CHAIN_COLS = ("chains", "chains_new", "chains_total", "chains_checked_at")

#: Columns migrations 152 and 153 added that the scan writes on every upsert.
#: Kept as a list so the INSERT, the ON CONFLICT clause and the value tuple
#: cannot drift apart — the shape of bug where a column is written on insert
#: and silently never refreshed afterwards.
_LINEAGE_COLS = (
    "family", "version", "params_total_b", "params_active_b", "quant",
    "variant_tags", "relation", "relation_target", "relation_confidence",
    "category", "interesting", "interesting_why",
)


#: Written by the judgement, refreshed by a scan only when it carries a value.
_JUDGED_COLS = ("interesting", "interesting_why")


def upsert_discovery(s: Any) -> str:
    """Insert (or refresh) one discovery from a ``ModelSuggestion``.

    New rows land as ``status='new'``. Re-seen rows keep their status
    (an acknowledged/installed/dismissed model must not silently revert to
    new) but refresh score/rationale/last_seen_at so the list reflects the
    latest scan. Returns 'new' on first sight, 'seen' on refresh.
    """
    from okuro.db import get_db

    db = get_db()
    existed = db.fetchone(
        "SELECT 1 FROM model_discoveries WHERE catalog_id = ?",
        (s.catalog_id,),
    )
    # `interesting` is the one judgement's (judgement.judge_discoveries),
    # which runs after the scan: a scan that did not judge (NULL) never
    # erases its verdict.
    lineage_updates = ",\n            ".join(
        (f"{c} = COALESCE(excluded.{c}, model_discoveries.{c})"
         if c in _JUDGED_COLS else f"{c} = excluded.{c}") for c in _LINEAGE_COLS)
    mode_updates = ",\n            ".join(
        f"{c} = COALESCE(excluded.{c}, model_discoveries.{c})" for c in _MODE_COLS)
    db.execute(
        f"""
        INSERT INTO model_discoveries (
            catalog_id, display_name, modality, min_vram_gb, fit_gpu, score,
            rationale, use_case, caveats, source_url, researched,
            commercial_status, commercial_allowed, license_id, status,
            evidence, first_seen_at, last_seen_at,
            {", ".join(_LINEAGE_COLS)},
            {", ".join(_MODE_COLS)}
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'new', ?,
                  datetime('now'), datetime('now'),
                  {", ".join("?" for _ in _LINEAGE_COLS)},
                  {", ".join("?" for _ in _MODE_COLS)})
        ON CONFLICT(catalog_id) DO UPDATE SET
            display_name = excluded.display_name,
            modality     = excluded.modality,
            min_vram_gb  = excluded.min_vram_gb,
            fit_gpu      = excluded.fit_gpu,
            score        = excluded.score,
            rationale    = excluded.rationale,
            use_case     = excluded.use_case,
            caveats      = excluded.caveats,
            source_url   = excluded.source_url,
            researched   = excluded.researched,
            commercial_status  = excluded.commercial_status,
            commercial_allowed = excluded.commercial_allowed,
            license_id         = excluded.license_id,
            evidence     = excluded.evidence,
            {lineage_updates},
            {mode_updates},
            last_seen_at = datetime('now')
        """,
        (
            s.catalog_id,
            s.display_name,
            s.modality,
            s.min_vram_gb,
            s.fit_gpu,
            s.score,
            s.rationale,
            s.use_case,
            s.caveats,
            s.source_url,
            1 if s.researched else 0,
            getattr(s, "commercial_status", "unknown"),
            1 if getattr(s, "commercial_allowed", False) else 0,
            getattr(s, "license_id", None),
            json.dumps(s.to_evidence()),
            getattr(s, "family", None),
            getattr(s, "version", None),
            getattr(s, "params_total_b", None),
            getattr(s, "params_active_b", None),
            getattr(s, "quant", None),
            json.dumps(list(getattr(s, "variant_tags", None) or [])),
            getattr(s, "relation", None),
            getattr(s, "relation_target", None),
            getattr(s, "relation_confidence", None),
            getattr(s, "category", None),
            _tri(getattr(s, "interesting", None)),
            getattr(s, "interesting_why", None) or None,
            *_mode_values(s),
        ),
    )
    return "seen" if existed else "new"


def _json_or_null(value) -> Optional[str]:
    return None if value is None else json.dumps(list(value))


def _mode_values(s: Any) -> tuple:
    """Values for :data:`_MODE_COLS`, in order. A missing attribute is NULL."""
    rung = getattr(s, "mode_rung", None)
    return (
        getattr(s, "pipeline_tag", None),
        _json_or_null(getattr(s, "source_tags", None)),
        getattr(s, "base_model", None),
        _json_or_null(getattr(s, "modes", None)),
        _json_or_null(getattr(s, "mode_claims", None)),
        None if rung is None else int(rung),
    )


def _tri(value) -> Optional[int]:
    """Three-state boolean → column value. NULL means the pass has not judged
    this row, which is a different fact from 0 — the rule migrations 152 and
    153 both set for `relation` and `interesting`."""
    return None if value is None else (1 if value else 0)


def mark_installed_if_new(catalog_id: str) -> bool:
    """Flag a discovery installed, but only from ``new``.

    A candidate the lineage pass finds IDENTICAL to an installed unit is not a
    discovery — it is the thing already on disk, which the exact-catalog_id
    dedup could never see because the release and the file are named
    differently. Only ``new`` is overwritten: ``acknowledged`` and
    ``dismissed`` are the user's own words about this row, and a scan never
    reverts them.
    """
    from okuro.db import get_db

    cur = get_db().execute(
        "UPDATE model_discoveries SET status = 'installed' "
        "WHERE catalog_id = ? AND status = 'new'",
        (catalog_id,),
    )
    return bool(getattr(cur, "rowcount", 0))


def record_category_scan(row: dict) -> None:
    """Record what one wanted category found this run — including nothing.

    An empty Discover list is ambiguous between "nothing was released" and
    "the scanner for this bucket is broken", and those need different actions.
    One row per category, replaced each run.
    """
    from okuro.db import get_db

    get_db().execute(
        """
        INSERT INTO model_category_scans (
            category, source, selector, fetched, passed_gate, published,
            interesting, zero_result, note, scanned_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
        ON CONFLICT(category) DO UPDATE SET
            source      = excluded.source,
            selector    = excluded.selector,
            fetched     = excluded.fetched,
            passed_gate = excluded.passed_gate,
            published   = excluded.published,
            interesting = excluded.interesting,
            zero_result = excluded.zero_result,
            note        = excluded.note,
            scanned_at  = datetime('now')
        """,
        (
            str(row.get("category") or ""),
            str(row.get("source") or ""),
            row.get("selector"),
            int(row.get("fetched") or 0),
            int(row.get("passed_gate") or 0),
            int(row.get("published") or 0),
            int(row.get("interesting") or 0),
            1 if row.get("zero_result") else 0,
            row.get("note"),
        ),
    )


def list_category_scans() -> list[dict]:
    """The per-category ledger of the last run, in declared order where known."""
    from okuro.db import get_db

    try:
        rows = get_db().fetchall(
            "SELECT category, source, selector, fetched, passed_gate, published, "
            "interesting, zero_result, note, scanned_at FROM model_category_scans")
    except Exception:
        return []
    out = [dict(r) for r in rows]
    for r in out:
        r["zero_result"] = bool(r.get("zero_result"))
    try:
        from .discovery import categories

        order = {c["name"]: i for i, c in enumerate(categories())}
    except Exception:
        order = {}
    out.sort(key=lambda r: (order.get(r["category"], 99), r["category"]))
    return out


def list_discoveries(
    *,
    status: Optional[str] = None,
    query: Optional[str] = None,
    include_dismissed: bool = False,
    limit: int = 100,
    category: Optional[str] = None,
    variants: str = "hide",
    interesting_only: bool = False,
) -> list[dict]:
    """Discoveries for the Discover tab.

    Default (no status): every row except ``dismissed`` (unless
    ``include_dismissed``), newest-and-highest-signal first — ``new`` models
    on top, then by score, then most-recently-seen. ``query`` substring-matches
    display_name / catalog_id / use_case so the tab's search box can filter the
    durable list without a live network round-trip.

    ``variants='hide'`` (the default) omits rows carrying an identity-variant
    tag (ai_models/lineage.IDENTITY_VARIANT_TAGS). Ruling 3: those rows are
    TAGGED and kept, and this is the toggle that decides whether they are on
    screen. ``variants='show'`` returns them too — except the rows okuro
    hides from every view (okuro.ai_models.hidden), which no toggle shows.
    Nothing is ever deleted.
    """
    from okuro.db import get_db

    clauses: list[str] = []
    params: list[Any] = []

    if status is not None:
        if status not in _VALID_STATUS:
            raise ValueError(f"status must be one of {_VALID_STATUS}")
        clauses.append("status = ?")
        params.append(status)
    elif not include_dismissed:
        clauses.append("status != 'dismissed'")

    if category:
        clauses.append("category = ?")
        params.append(category)

    if interesting_only:
        clauses.append("interesting = 1")

    if str(variants or "hide").lower() != "show":
        # A row is hidden when its tag array contains one of the identity
        # variants. LIKE over the JSON array is exact enough because the tags
        # are a closed vocabulary written by one writer, quoted, and none is a
        # substring of another. A NULL array (never scanned by the P4 pass) is
        # kept: absence of a tag is not the presence of one.
        from .lineage import IDENTITY_VARIANT_TAGS

        for tag in sorted(IDENTITY_VARIANT_TAGS):
            clauses.append("COALESCE(variant_tags, '[]') NOT LIKE ?")
            params.append(f'%"{tag}"%')

    from .hidden import not_hidden_sql, shows_hidden, visible

    if not shows_hidden():
        cond, args = not_hidden_sql()
        clauses.append(cond)
        params.extend(args)

    if query and query.strip():
        like = f"%{query.strip().lower()}%"
        clauses.append(
            "(lower(display_name) LIKE ? OR lower(catalog_id) LIKE ? "
            "OR lower(COALESCE(use_case, '')) LIKE ?)"
        )
        params.extend([like, like, like])

    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    params.append(int(limit))
    have = _table_cols()
    cols = (list(_COLS) + [c for c in _INSTALL_COLS if c in have]
            + [c for c in _CHAIN_COLS if c in have])
    rows = get_db().fetchall(
        f"""
        SELECT {", ".join(cols)}
        FROM model_discoveries
        {where}
        ORDER BY (status = 'new') DESC, score DESC, last_seen_at DESC
        LIMIT ?
        """,
        tuple(params),
    )
    # the SQL kept hidden tags and buckets out; names carrying them too
    return visible(_shape(r) for r in rows)


def _table_cols() -> set[str]:
    from okuro.db import get_db

    try:
        return {r["name"] for r in
                get_db().fetchall("PRAGMA table_info(model_discoveries)")}
    except Exception:
        return set()


def set_status(catalog_id: str, status: str) -> bool:
    """Update a discovery's lifecycle status. Returns False if unknown id."""
    if status not in _VALID_STATUS:
        raise ValueError(f"status must be one of {_VALID_STATUS}")
    from okuro.db import get_db

    cur = get_db().execute(
        "UPDATE model_discoveries SET status = ? WHERE catalog_id = ?",
        (status, catalog_id),
    )
    return bool(getattr(cur, "rowcount", 0))


def mark_installed(catalog_id: str) -> bool:
    """Flag a discovery installed — called when a pull completes."""
    return set_status(catalog_id, "installed")


def _shape(row: dict) -> dict:
    """DB row → API dict (bool coercion, no evidence blob in the list)."""
    out = dict(row)
    out["researched"] = bool(out.get("researched"))
    if "commercial_allowed" in out and out["commercial_allowed"] is not None:
        out["commercial_allowed"] = bool(out["commercial_allowed"])
    # `interesting` stays three-state: None means the P4 pass has not judged
    # this row, which the UI renders differently from a judged "no".
    if out.get("interesting") is not None:
        out["interesting"] = bool(out["interesting"])
    raw = out.get("variant_tags")
    if isinstance(raw, str):
        try:
            out["variant_tags"] = json.loads(raw)
        except (ValueError, TypeError):
            out["variant_tags"] = []
    elif raw is None:
        out["variant_tags"] = []
    # `modes` stays three-state like `interesting`: None = not classified.
    if isinstance(out.get("modes"), str):
        try:
            out["modes"] = json.loads(out["modes"])
        except (ValueError, TypeError):
            out["modes"] = None
    # `chains` three-state too: None = never derived, [] = unlocks nothing.
    if isinstance(out.get("chains"), str):
        try:
            out["chains"] = json.loads(out["chains"])
        except (ValueError, TypeError):
            out["chains"] = None
    from .lineage import IDENTITY_VARIANT_TAGS

    out["identity_variants"] = [t for t in out["variant_tags"]
                                if t in IDENTITY_VARIANT_TAGS]
    return out


# --- D2d: re-classification after a classifier change ------------------------------


def _stored_templates(db) -> Any:
    """The augmented ComfyUI templates index from the feed state, as the
    daily feed builds it (index + per-template files with their roles)."""
    from .feeds import _loads, augmented_index

    try:
        r = db.fetchone("SELECT value FROM model_feed_state WHERE key = 'comfy.index'")
        index = _loads(r["value"]) if r and r["value"] else None
    except Exception:  # noqa: BLE001 — no feeds yet
        return None
    if index is None:
        return None
    stored: dict[str, list[dict]] = {}
    try:
        for row in db.fetchall("SELECT template, model_file, url, directory, repo_id "
                               "FROM comfy_template_models"):
            stored.setdefault(row["template"], []).append(dict(row))
    except Exception:  # noqa: BLE001
        pass
    return augmented_index(index, stored)


def _evidence_of(row: dict):
    from . import mode_classifier as C

    try:
        tags = json.loads(row.get("source_tags") or "[]")
    except ValueError:
        tags = []
    repo = str(row["catalog_id"]).split(":", 1)[1]
    card = {"base_model": row["base_model"]} if row.get("base_model") else {}
    return C.evidence_from_hf({"id": repo, "pipeline_tag": row.get("pipeline_tag"),
                               "tags": tags, "cardData": card})


def _civitai_rows(db) -> list[dict]:
    try:
        return [dict(r) for r in db.fetchall(
            "SELECT catalog_id, display_name, modes, mode_claims FROM model_discoveries "
            "WHERE catalog_id LIKE 'civitai:%' AND mode_claims IS NOT NULL")]
    except Exception:  # noqa: BLE001
        return []


def _civitai_reclassified(row: dict):
    """D2e for a stored Civitai row: its baseModel / type are not stored, so
    the row is not re-run through the ladder; only the Civitai user-tag rule
    is re-applied to the claims it holds (a tag counts when the name says
    it). None = nothing to re-derive."""
    from . import mode_classifier as C
    from . import modes as M

    try:
        raw = json.loads(row.get("mode_claims") or "[]")
    except ValueError:
        return None
    claims = [C.ModeClaim(c["mode"], c["source"], int(c["rung"]), float(c["confidence"]),
                          c.get("evidence") or "")
              for c in raw if isinstance(c, dict) and c.get("mode") in M.MODES]
    if not any(c.rung == 2 for c in claims):
        return None
    ev = C.ModeEvidence(source="civitai", name=row.get("display_name") or "")
    kept = [c for c in claims if c.rung != 3 or C._civitai_tag_named(ev, c)]
    modes, dropped = M.refined(c.mode for c in kept)
    return C.Classification(modes=modes, claims=[c for c in kept if c.mode in modes],
                            rung=min((c.rung for c in kept), default=None),
                            refined_away=dropped)


def reclassify_discoveries(*, dry_run: bool = False, db=None,
                           templates_index: Any = "auto") -> dict:
    """Re-run the mode classifier over every stored HuggingFace discovery from
    the evidence the row already holds (``pipeline_tag``, ``source_tags`` —
    which carry ``base_model:*`` and ``diffusers:*`` —, ``base_model``) and the
    stored templates index. No network. Civitai rows: their baseModel / type
    are not stored, so only the D2e user-tag rule is re-applied to the claims
    they hold (:func:`_civitai_reclassified`).

    Base inheritance reads the base's row from the same table (classified
    WITHOUT a base lookup — no recursion), else its stored modes.

    ``dry_run`` computes and reports, writes nothing. Returns counts and the
    changed rows ``{catalog_id, before, after}``."""
    from . import mode_classifier as C

    if db is None:
        from okuro.db import get_db

        db = get_db()
    try:
        rows = [dict(r) for r in db.fetchall(
            "SELECT catalog_id, pipeline_tag, source_tags, base_model, modes "
            "FROM model_discoveries WHERE catalog_id LIKE 'huggingface:%' "
            "AND source_tags IS NOT NULL")]
    except Exception as exc:  # noqa: BLE001 — table predates migration 172
        return {"status": "skipped", "reason": str(exc)}
    idx = _stored_templates(db) if templates_index == "auto" else templates_index
    by_repo = {r["catalog_id"].split(":", 1)[1]: r for r in rows}
    memo: dict[str, Optional[list[str]]] = {}

    def base_lookup(repo: str) -> Optional[list[str]]:
        if repo in memo:
            return memo[repo]
        r = by_repo.get(repo)
        modes = (C.classify(_evidence_of(r), templates_index=idx).modes
                 if r is not None else None)
        memo[repo] = modes
        return modes

    changed: list[dict] = []
    for r in rows + _civitai_rows(db):
        if r["catalog_id"].startswith("civitai:"):
            cls = _civitai_reclassified(r)
            if cls is None:
                continue
        else:
            cls = C.classify(_evidence_of(r), templates_index=idx, base_lookup=base_lookup)
        try:
            before = json.loads(r.get("modes") or "null")
        except ValueError:
            before = None
        if before == cls.modes:
            continue
        changed.append({"catalog_id": r["catalog_id"], "before": before,
                        "after": list(cls.modes)})
        if not dry_run:
            db.execute(
                "UPDATE model_discoveries SET modes = ?, mode_claims = ?, mode_rung = ? "
                "WHERE catalog_id = ?",
                (json.dumps(cls.modes),
                 json.dumps([c.to_dict() for c in cls.claims]),
                 cls.rung, r["catalog_id"]))
    return {"status": "ok", "dry_run": dry_run, "rows": len(rows),
            "changed": len(changed), "templates": idx is not None,
            "changes": changed}


def fill_source_types(*, dry_run: bool = False, db=None, get_json=None,
                      pause_s: float = 1.0, limit: Optional[int] = None) -> dict:
    """Add Civitai's upload type (``type:<T>``, catalog.CIVITAI_TYPE_TAG) to
    the stored Civitai rows that predate it (2026-10-28) — what tells a LoRA
    from a full checkpoint (capabilities.artifact_kind). One metadata GET per
    row through the Civitai adapter (never a weight byte), ``pause_s`` apart;
    a row whose record does not answer is left as it is. A scan that sees the
    row again writes the same word itself."""
    import time

    from .catalog import CIVITAI_TYPE_TAG
    from .sources import adapter

    if db is None:
        from okuro.db import get_db

        db = get_db()
    civ = adapter("civitai")
    rows = [dict(r) for r in db.fetchall(
        "SELECT catalog_id, source_tags FROM model_discoveries "
        "WHERE catalog_id LIKE 'civitai:%'")]
    todo = []
    for r in rows:
        tags = json.loads(r.get("source_tags") or "[]") or []
        if not any(str(t).lower().startswith(CIVITAI_TYPE_TAG) for t in tags):
            todo.append((r["catalog_id"], tags))
    if limit is not None:
        todo = todo[:limit]
    filled, missed, types = [], [], {}
    for i, (cid, tags) in enumerate(todo):
        if i and pause_s:
            time.sleep(pause_s)
        rec = civ.record(cid.split(":", 1)[1], get_json=get_json)
        ctype = rec.get("type") if isinstance(rec, dict) else None
        if not ctype:
            missed.append(cid)
            continue
        types[ctype] = types.get(ctype, 0) + 1
        filled.append(cid)
        if not dry_run:
            db.execute("UPDATE model_discoveries SET source_tags = ? WHERE catalog_id = ?",
                       (json.dumps(list(tags) + [f"{CIVITAI_TYPE_TAG}{ctype}"]), cid))
    return {"status": "ok", "dry_run": dry_run, "rows": len(todo), "filled": len(filled),
            "missed": missed, "types": types}


__all__ = [
    "fill_source_types",
    "upsert_discovery",
    "list_discoveries",
    "list_category_scans",
    "mark_installed_if_new",
    "record_category_scan",
    "set_status",
    "mark_installed",
    "reclassify_discoveries",
]
