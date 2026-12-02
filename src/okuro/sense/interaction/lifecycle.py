### SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Age-tier trace sessions; archive, then compact, analyzed ones older than 30 days; human turns are never compacted.
# index: imports | TIERS | _COMPACTABLE | tier_for_age | refresh_tiers | mark_analyzed | compact_traces | _archive_unwritable | _archive_then_null | run_lifecycle | tier_report
# AGENT_HEADER_END -->
"""Trace lifecycle — tier by age, archive and compact what has been analyzed.

ARCHIVE FIRST (owner decision 2026-11-23, option A). A body leaves the DB only
after the session's cold archive (:mod:`okuro.sense.distill.archive`, zstd on
the archive volume) has been written AND read back, and only when the body in
the DB is byte-for-byte the one the read-back holds. The DB keeps the last 30
days in full; older sessions keep their skeleton and every input-side turn,
and the archive keeps the rest. Before this, the cool pass nulled 2.48 GB of
tool_result bodies with no copy anywhere.

The trace store is 943 818 events and ~4.3 GB of a 7.2 GB database, and it
grows every ten minutes. It cannot be left unmanaged, and it must not be
deleted: a standing constraint records that ``agent_events`` is the
load-bearing corpus, not dead mass.

The resolution is compaction rather than deletion. Bodies are nulled; the
event skeleton — timing, DAG edges, tool names, token counts — survives
forever, so every aggregate metric remains computable on a compacted session.

Tiers
-----
==========  ========  ====================================================
Tier        Age       Retained
==========  ========  ====================================================
``hot``     0-30 d    everything verbatim
``warm``    30-90 d   input-side turns + skeleton; the rest is archived
``cool``    90-180 d  input-side turns + skeleton; the rest is archived
``cold``    >180 d    input-side turns + skeleton; the rest is archived
==========  ========  ====================================================

Two invariants, both enforced in :func:`compact_traces`:

**Input-side turns are never compacted, at any tier.** They are 2.8% of the
corpus by bytes and 100% of the signal this pipeline reads. Compacting them to
reclaim space would be trading the entire purpose of the store for 89 MB.

**A session is only compactable once it has been analyzed.** ``trace_lifecycle
.analyzed_at`` gates it. Compacting first would discard evidence before anyone
looked at it, which is the one failure mode that cannot be undone.

A third gate was added once the first two proved insufficient. Analysis is not
the only consumer of raw text: two modules rebuild a derived index by
LIKE-scanning it, and neither is visible from here. **A session is only
compactable once every registered text extractor has harvested it** — see
:mod:`.extractors`. The gate fails closed and counts its refusals by reason, so
"nothing was eligible" and "the registry blocked 2000 sessions" can never look
the same in the output.

Measured shape of the corpus, which is what makes this worth doing::

    tool_result  292 502 events  2 114 MB   66%
    assistant    522 527 events  1 259 MB   39%
    user          25 746 events     89 MB  2.8%   <- never compacted
    progress+sys 103 125 events    115 MB  3.6%
"""

from __future__ import annotations

import logging

log = logging.getLogger(__name__)

# (tier, max_age_days). None = unbounded.
TIERS: tuple[tuple[str, int | None], ...] = (
    ("hot", 30),
    ("warm", 90),
    ("cool", 180),
    ("cold", None),
)

# Event types whose bodies each tier gives up to the archive. Note the
# absence of 'user'. The owner chose "keep the last 30 days in full"
# (2026-11-23), so every tier past hot drops the same set; the tiers stay for
# reporting and so a future policy can differ per band again.
_ARCHIVED_TYPES: tuple[str, ...] = ("tool_result", "assistant", "progress", "system")
_COMPACTABLE: dict[str, tuple[str, ...]] = {
    "hot": (),
    "warm": _ARCHIVED_TYPES,
    "cool": _ARCHIVED_TYPES,
    "cold": _ARCHIVED_TYPES,
}


def tier_for_age(age_days: float) -> str:
    """Return the tier an event of this age belongs to."""
    for tier, max_days in TIERS:
        if max_days is None or age_days <= max_days:
            return tier
    return "cold"


def refresh_tiers() -> dict:
    """Recompute ``trace_lifecycle.tier`` for every traced session.

    Cheap and idempotent — one UPDATE per tier band driven by ``last_ts``.
    """
    from okuro.db import get_db

    db = get_db()

    with db.write():
        # Ensure every traced session has a lifecycle row.
        db.execute(
            """
            INSERT INTO trace_lifecycle (native_session_id, tier)
            SELECT a.session_id, 'hot'
            FROM agent_sessions a
            WHERE NOT EXISTS (
                SELECT 1 FROM trace_lifecycle l
                WHERE l.native_session_id = a.session_id
            )
            """
        )

        lower = 0
        for tier, max_days in TIERS:
            if max_days is None:
                db.execute(
                    """
                    UPDATE trace_lifecycle SET tier = ?, updated_at = datetime('now')
                    WHERE native_session_id IN (
                        SELECT session_id FROM agent_sessions
                        WHERE julianday('now') - julianday(
                            replace(replace(last_ts,'T',' '),'Z','')) > ?
                    )
                    """,
                    (tier, lower),
                )
            else:
                db.execute(
                    """
                    UPDATE trace_lifecycle SET tier = ?, updated_at = datetime('now')
                    WHERE native_session_id IN (
                        SELECT session_id FROM agent_sessions
                        WHERE julianday('now') - julianday(
                            replace(replace(last_ts,'T',' '),'Z','')) > ?
                          AND julianday('now') - julianday(
                            replace(replace(last_ts,'T',' '),'Z','')) <= ?
                    )
                    """,
                    (tier, lower, max_days),
                )
                lower = max_days

    rows = db.fetchall(
        "SELECT tier, COUNT(*) AS n FROM trace_lifecycle GROUP BY tier"
    )
    return {r["tier"]: r["n"] for r in rows}


def mark_analyzed(native_session_ids: list[str], batch_id: str) -> int:
    """Record that these sessions fed an analysis batch — unlocks compaction."""
    from okuro.db import get_db

    if not native_session_ids:
        return 0
    db = get_db()
    with db.write():
        for sid in native_session_ids:
            db.execute(
                """
                INSERT INTO trace_lifecycle
                    (native_session_id, tier, analyzed_at, analyzed_batch)
                VALUES (?, 'hot', datetime('now'), ?)
                ON CONFLICT(native_session_id) DO UPDATE SET
                    analyzed_at    = datetime('now'),
                    analyzed_batch = excluded.analyzed_batch,
                    updated_at     = datetime('now')
                """,
                (sid, batch_id),
            )
    return len(native_session_ids)


def compact_traces(dry_run: bool = True, limit: int | None = None,
                   require_analyzed: bool = True) -> dict:
    """Archive, then null, the bodies of compactable events past the hot tier.

    A session is a candidate while it still STORES a compactable body — that
    is measured here per session, not read from a flag. A done-flag stranded
    every session the cool pass had touched: the cold pass never saw them
    again (measured 2026-11-23: 489 MB of 180 d+ assistant bodies).

    Args:
        dry_run: Report what would be reclaimed without writing. Default True —
            this function destroys content, so the caller opts in explicitly.
        limit: Cap sessions processed in one pass.
        require_analyzed: Only touch sessions that already fed an analysis
            batch. Turning this off discards evidence nobody has read; it
            exists for reprocessing a corpus whose findings are already
            recorded, not for routine use.

    Returns:
        Per-tier counts and three byte figures that must not be conflated:
        ``bytes_reclaimed`` is what the allowed set gives up, ``blocked_bytes``
        is what the extractor gate held back, and ``candidate_bytes`` is their
        sum — the tier-eligible mass, i.e. the number to compare against an
        earlier dry run. ``refused_by_reason`` says why the difference exists.
    """
    from okuro.db import get_db

    from . import extractors

    db = get_db()

    results: dict[str, dict] = {}
    total_reclaimed = 0
    total_nulled = 0
    total_blocked_bytes = 0
    total_blocked_events = 0
    refused_by_reason: dict[str, int] = {}

    # Fail closed, once, before any session: with no writable archive volume
    # nothing may be nulled, and saying so per session would bury the cause.
    archive_refusal = None if dry_run else _archive_unwritable()

    for tier in ("warm", "cool", "cold"):
        types = _COMPACTABLE[tier]
        if not types:
            continue

        where = ["l.tier = ?"]
        params: list = [tier]
        if require_analyzed:
            # Eligibility is "the evidence has been extracted", not "this
            # session appeared in a findings batch". The analysis window is a
            # rolling 7-37 days, so a per-session analysis gate would leave
            # every session older than 37 days permanently ineligible —
            # measured, that stranded 3784 cool/cold sessions, i.e. the entire
            # population compaction exists to serve.
            #
            # A completed detector scan IS the extraction: markers and their
            # evidence are persisted independently of any batch, and findings
            # are a rolling synthesis on top rather than a per-session
            # artifact. So either signal unlocks compaction.
            where.append(
                "(l.analyzed_at IS NOT NULL"
                " OR EXISTS (SELECT 1 FROM interaction_scanned s"
                "            WHERE s.native_session_id = l.native_session_id))"
            )

        sql = f"""
            SELECT l.native_session_id
            FROM trace_lifecycle l
            WHERE {' AND '.join(where)}
        """
        if limit is not None:
            sql += f" LIMIT {int(limit)}"

        sessions = [r["native_session_id"] for r in db.fetchall(sql, tuple(params))]
        if not sessions:
            results[tier] = {"sessions": 0, "events_nulled": 0, "bytes_reclaimed": 0}
            continue

        type_placeholders = ",".join("?" * len(types))
        tier_reclaimed = 0
        tier_nulled = 0
        tier_changed = 0

        # Measure all sessions in ONE grouped pass. Per-session measurement
        # queries looked harmless but ran 3784 scans over a 943k-row table and
        # did not finish inside two minutes; the grouped form is a single scan.
        measured_by_session: dict[str, tuple[int, int]] = {}
        batch = 400
        for i in range(0, len(sessions), batch):
            chunk = sessions[i : i + batch]
            sid_placeholders = ",".join("?" * len(chunk))
            for row in db.fetchall(
                f"""
                SELECT session_id,
                       COUNT(*) AS n,
                       COALESCE(SUM(LENGTH(COALESCE(text,'')) +
                                    LENGTH(COALESCE(content_json,''))), 0) AS bytes
                FROM agent_events
                WHERE session_id IN ({sid_placeholders})
                  AND type IN ({type_placeholders})
                  AND (text IS NOT NULL OR content_json IS NOT NULL)
                GROUP BY session_id
                """,
                (*chunk, *types),
            ):
                measured_by_session[row["session_id"]] = (
                    row["n"] or 0,
                    row["bytes"] or 0,
                )

        # THE EXTRACTOR GATE. Fail closed: a session no registered extractor
        # has harvested THROUGH ITS LAST EVENT keeps its bodies, because that
        # text may be the only copy of a link somebody rebuilds from later.
        # extractors.refusals() keys its answer by reason — never scanned,
        # scanned but overtaken by later events, or no extractor covering
        # these types at all — so a blocked run never reads as an empty one.
        blocked: dict[str, set[str]] = {}
        for reason, missing in extractors.refusals(db, sessions, types).items():
            refused_by_reason[reason] = refused_by_reason.get(reason, 0) + len(missing)
            blocked.setdefault(reason, set()).update(missing)
        if archive_refusal:
            refused_by_reason[archive_refusal] = (
                refused_by_reason.get(archive_refusal, 0) + len(sessions)
            )
            blocked.setdefault(archive_refusal, set()).update(sessions)
        blocked_sids = set().union(*blocked.values()) if blocked else set()
        if blocked_sids:
            log.warning(
                "compact_traces: %s tier — %d of %d sessions refused by the "
                "extractor registry (%s). Run extractors.harvest_all() first.",
                tier, len(blocked_sids), len(sessions),
                ", ".join(sorted(blocked)),
            )

        tier_blocked_bytes = 0
        tier_blocked_events = 0

        for sid in sessions:
            n, nbytes = measured_by_session.get(sid, (0, 0))
            if n == 0:
                continue

            if sid in blocked_sids:
                tier_blocked_events += n
                tier_blocked_bytes += nbytes
                continue

            if dry_run:
                tier_nulled += n
                tier_reclaimed += nbytes
                continue

            done = _archive_then_null(db, sid, tier, types)
            if done.get("refused"):
                reason = done["refused"]
                refused_by_reason[reason] = refused_by_reason.get(reason, 0) + 1
                tier_blocked_events += n
                tier_blocked_bytes += nbytes
                continue
            tier_nulled += done["events_nulled"]
            tier_reclaimed += done["bytes_reclaimed"]
            tier_changed += done["changed_since_archive"]

        results[tier] = {
            "sessions": len(sessions),
            "refused_sessions": len(blocked_sids),
            "events_nulled": tier_nulled,
            "bytes_reclaimed": tier_reclaimed,
            "blocked_events": tier_blocked_events,
            "blocked_bytes": tier_blocked_bytes,
            # Bodies that differed from the archive's read-back at null time —
            # re-ingested or re-redacted in between. Kept, and picked up by the
            # next pass, which archives the new body first.
            "changed_since_archive": tier_changed,
        }
        total_reclaimed += tier_reclaimed
        total_nulled += tier_nulled
        total_blocked_bytes += tier_blocked_bytes
        total_blocked_events += tier_blocked_events

    candidate_bytes = total_reclaimed + total_blocked_bytes
    return {
        "dry_run": dry_run,
        "by_tier": results,
        "events_nulled": total_nulled,
        "bytes_reclaimed": total_reclaimed,
        "mb_reclaimed": round(total_reclaimed / 1048576.0, 1),
        # The tier-eligible mass, gate or no gate. This is the figure to
        # compare against an earlier dry run: it does not move when the
        # registry blocks something, so a shrinking reclaim and a growing
        # refusal count stay tellable apart.
        "candidate_events": total_nulled + total_blocked_events,
        "candidate_bytes": candidate_bytes,
        "candidate_mb": round(candidate_bytes / 1048576.0, 1),
        "blocked_events": total_blocked_events,
        "blocked_bytes": total_blocked_bytes,
        "blocked_mb": round(total_blocked_bytes / 1048576.0, 1),
        "refused_by_reason": refused_by_reason,
    }


def _archive_unwritable() -> str | None:
    """The refusal reason when no archive volume may be written, else None."""
    from okuro.sense.distill import archive

    try:
        archive._assert_writable_root()
    except archive.ArchiveError as exc:
        log.warning("compact_traces: nothing compacted — %s", exc)
        return "archive_not_configured"
    return None


def _archive_then_null(db, sid: str, tier: str, types: tuple[str, ...]) -> dict:
    """Archive one session, then null only bodies the read-back proves are saved.

    The archive is written OUTSIDE the write lock (compression and fsync are
    file I/O — d3c276ad); the comparison and the UPDATE happen INSIDE it, so a
    row re-ingested between the two keeps its body instead of being nulled
    against an older archive.
    """
    from okuro.sense.distill import archive

    cols = ", ".join(archive.EVENT_COLUMNS)
    rows = [
        dict(r)
        for r in db.fetchall(
            f"SELECT {cols} FROM agent_events WHERE session_id = ?", (sid,)
        )
    ]
    try:
        result, saved = archive.archive_session(sid, rows)
    except archive.ArchiveError as exc:
        log.warning("compact_traces: %s kept its bodies — %s", sid, exc)
        return {"refused": "archive_failed"}

    saved_body = {r.get("uuid"): (r.get("text"), r.get("content_json")) for r in saved}
    type_placeholders = ",".join("?" * len(types))
    nulled = 0
    nbytes = 0
    changed = 0
    with db.write():
        current = db.fetchall(
            f"""
            SELECT uuid, text, content_json FROM agent_events
            WHERE session_id = ?
              AND type IN ({type_placeholders})
              AND type != 'user'
              AND (text IS NOT NULL OR content_json IS NOT NULL)
            """,
            (sid, *types),
        )
        safe: list[str] = []
        for r in current:
            if saved_body.get(r["uuid"]) == (r["text"], r["content_json"]):
                safe.append(r["uuid"])
                nbytes += len(r["text"] or "") + len(r["content_json"] or "")
            else:
                changed += 1
        for i in range(0, len(safe), 500):
            chunk = safe[i : i + 500]
            # type='user' is absent from every _COMPACTABLE tuple; the guard
            # keeps that invariant local rather than implied.
            db.execute(
                f"""
                UPDATE agent_events SET text = NULL, content_json = NULL
                WHERE uuid IN ({",".join("?" * len(chunk))}) AND type != 'user'
                """,
                tuple(chunk),
            )
        nulled = len(safe)
        db.execute(
            """
            UPDATE trace_lifecycle
            SET compacted_at       = datetime('now'),
                compacted_tier     = ?,
                bytes_reclaimed    = bytes_reclaimed + ?,
                events_nulled      = events_nulled + ?,
                archived_at        = datetime('now'),
                archive_path       = ?,
                archive_sha256     = ?,
                archive_events     = ?,
                archive_generation = ?,
                updated_at         = datetime('now')
            WHERE native_session_id = ?
            """,
            (tier, nbytes, nulled, str(result.path), result.sha256,
             result.event_count, result.generation, sid),
        )
    return {
        "events_nulled": nulled,
        "bytes_reclaimed": nbytes,
        "changed_since_archive": changed,
    }


def run_lifecycle(compact: bool = True, limit: int | None = None) -> dict:
    """Daemon entry point: harvest, re-tier everything, then compact.

    ``compact`` defaults to True here, unlike :func:`compact_traces`, because
    the scheduled job exists to actually reclaim space. The eligibility gate
    still holds — only analyzed sessions past the hot tier are touched, each archived first, and input-side
    turns are never in scope.

    Two things this used to get wrong:

    **It starved.** ``limit`` defaulted to 500 sessions per weekly run against
    a backlog of 2403 eligible cool/cold sessions holding 688 MB, so the
    scheduled job could never catch up — it reclaimed roughly a fifth of the
    standing backlog per week while new sessions kept aging in. ``None`` now
    means run to completion; pass an explicit ``limit`` only to bound an
    experiment. The first run after this change carries the whole backlog and
    is correspondingly long, which is why the task sits in its own slot.

    **It nulled before extracting.** :func:`extractors.harvest_all` now runs
    first, so the registered raw-text consumers have persisted their hits
    before anything is destroyed. The gate inside :func:`compact_traces` is
    the belt to this braces: if the harvest fails, compaction refuses rather
    than proceeding on stale coverage.
    """
    from okuro.system.job_status import finish

    from . import extractors

    harvest = extractors.harvest_all()
    tiers = refresh_tiers()
    result = {"harvest": harvest, "tiers": tiers}
    result["compaction"] = compact_traces(dry_run=not compact, limit=limit)
    # A failed harvest is reported in the dict the daemon never reads, and
    # the gate quietly refuses its sessions: the run did not do all its work
    # (okuro.system.job_status). Raised AFTER tiers + compaction, which ran.
    failed = [f"{name}: {r['error']}" for name, r in harvest.items()
              if isinstance(r, dict) and r.get("error")]
    finish(len(harvest) - len(failed), len(failed), "raw-text harvests",
           why="; ".join(failed)[:300])
    return result


def tier_report() -> dict:
    """Current tier distribution with live byte weight and analysis coverage."""
    from okuro.db import get_db

    db = get_db()

    rows = db.fetchall(
        """
        SELECT l.tier,
               COUNT(*) AS sessions,
               SUM(CASE WHEN l.analyzed_at  IS NOT NULL THEN 1 ELSE 0 END) AS analyzed,
               SUM(CASE WHEN l.compacted_at IS NOT NULL THEN 1 ELSE 0 END) AS compacted,
               SUM(l.bytes_reclaimed) AS reclaimed
        FROM trace_lifecycle l
        GROUP BY l.tier
        """
    )

    live = db.fetchone(
        """
        SELECT COUNT(*) AS events,
               COALESCE(SUM(LENGTH(COALESCE(text,'')) +
                            LENGTH(COALESCE(content_json,''))), 0) AS bytes
        FROM agent_events
        """
    ) or {}

    return {
        "tiers": [dict(r) for r in rows],
        "live_events": live.get("events", 0),
        "live_mb": round((live.get("bytes") or 0) / 1048576.0, 1),
    }
