### SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Store maintenance primitives whose failure mode is silence — freelist reclamation, so far.
# index: imports | CHUNK_PAGES | freelist_count | vacuum_freelist | incremental_vacuum
# AGENT_HEADER_END -->
"""Maintenance operations on the SQLite store.

What lives here is narrower than "database utilities": these are the
operations that **fail silently**. Nothing raises, nothing logs, and the
caller's next line reads as though the work happened. A helper is the only
place to put the knowledge that it did not.

This module exists because two callers had grown their own copy of the same
reclamation logic with two different return contracts — see
:func:`incremental_vacuum`.
"""

from __future__ import annotations

import logging
import time

log = logging.getLogger(__name__)

#: Pages per incremental_vacuum chunk (100 MiB at 4096 B). Measured 2026-10-05
#: on a copy of the 10.2 GiB store: 1.9 s mean, 2.9 s max per chunk, so one
#: chunk holds the writer lock for ~3 s at most.
CHUNK_PAGES = 25_600


def freelist_count(db) -> int:
    """Pages currently on the freelist, or 0 if the store cannot say."""
    row = db.fetchone("PRAGMA freelist_count")
    if not row:
        return 0
    return int(next(iter(row.values())))


def vacuum_freelist(db, pages: int | None = None, chunk: int = CHUNK_PAGES) -> dict:
    """Return freed pages to the OS in chunks of at most ``chunk`` pages.

    Each chunk is its own ``db.write()`` transaction, so the writer lock is
    held ~3 s at a time and every chunk is charged to the duty budget
    (okuro.db.write_budget): once the burst is spent the helper sleeps between
    chunks and other writers get the lock. One un-chunked call holds it for
    the whole freelist (measured ~1.9 s per 100 MiB).

    Returns ``{"pages_freed", "chunks", "chunk_s" (list), "lock_s" (sum)}``.
    """
    before = freelist_count(db)
    budget = before if pages is None else min(before, max(0, int(pages)))
    left, timings = budget, []
    while left > 0:
        n = min(chunk, left)
        sql = f"PRAGMA incremental_vacuum({int(n)})"
        t0 = time.monotonic()
        with db.write():
            # Chained .fetchall(): the drain IS the reclamation (see below).
            db.conn.execute(sql).fetchall()
        timings.append(round(time.monotonic() - t0, 2))
        log.info("incremental_vacuum: chunk %d, %d pages in %.2f s",
                 len(timings), n, timings[-1])
        left -= n
        if freelist_count(db) == 0:
            break
    freed = max(0, before - freelist_count(db))
    return {"pages_freed": freed, "chunks": len(timings), "chunk_s": timings,
            "lock_s": round(sum(timings), 2)}


def incremental_vacuum(db, pages: int | None = None) -> int:
    """Return freed pages to the OS. **Returns the number of pages freed.**

    That sentence is the reason this function exists in one place. Two
    implementations of this logic previously coexisted — one returning pages
    freed, the other returning the freelist count *remaining* — under the same
    name and the same ``int`` return type. Nothing would have caught a caller
    reading one as the other; it would simply have reported a wrong number
    forever. Pages freed is the actionable figure, so that is the contract, and
    naming it here is what keeps it from drifting back apart.

    The ``.fetchall()`` IS the reclamation, not a formality. ``PRAGMA
    incremental_vacuum`` frees ONE page per step and reports each through the
    cursor, so a call whose cursor is dropped frees exactly one page while
    reading like "reclaim the freelist". Both halves measured:

    * scratch store — freelist 1002 -> 1001 unconsumed, 1002 -> 0 drained;
    * live store, 2026-08-13 runbook — 150,709 -> 150,708 unconsumed,
      -> 0 drained, 589 MB returned to the OS.

    Requires ``auto_vacuum=INCREMENTAL``. That setting lives in the database
    header and cannot be switched on after the header exists without a full
    VACUUM, so a store created without it silently frees nothing here — the
    live store is already ``auto_vacuum=2``.

    No VACUUM and no checkpoint from this function. In WAL mode VACUUM parks
    its output in the WAL, and measuring the result without verifying the
    checkpoint actually ran has already produced a report of
    "-9,753 MB reclaimed" once.

    Args:
        db: an okuro store (anything with ``.conn``, ``.fetchone``, ``.write()``).
        pages: cap the work at N pages. ``None`` drains the whole freelist.

    Chunked: this is :func:`vacuum_freelist` (≤ CHUNK_PAGES per write
    transaction, duty-budget paced), returning only the page count.

    Returns:
        Pages freed — ``freelist_count`` before minus after, never negative.
    """
    return vacuum_freelist(db, pages)["pages_freed"]
