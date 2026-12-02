### SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The weekly lesson batch — five mined lesson candidates okuro puts in front of the owner, one per distinct defect.
# index: imports | BATCH_SIZE | iso_week | pick_week | current_picks
# AGENT_HEADER_END -->
"""The weekly lesson batch (owner decision 2026-11-23, option L1).

Mining works and the review page works; what never happened is a decision —
907 candidates, 0 approved, 0 rejected (measured 2026-11-23). So okuro brings
the decision to him: each ISO week, five candidates, into "Needs you".

* **Five, once.** :func:`pick_week` writes the week's set the first time it
  runs in that week and returns the same set on every later call. A decided
  pick drops out of :func:`current_picks`; its slot is NOT refilled before
  next week.
* **One per defect.** The candidate with the most independent runs per
  distinct (lesson_class, target_surface, target_ref) — runs, not sessions,
  because sessions are inflated by subagent fan-out (lessons.RUN_KEY_SQL). Mining re-emits the same
  defect across weekly runs (memory bcb438df), and five copies of one defect
  would spend the week on one question.
* **Nothing here decides.** Approve and reject stay on the Lessons page and
  its API (``orchestrator/api/lessons.py``); this module only chooses what is
  shown. A lesson is in force only after he approves it, as before.
"""

from __future__ import annotations

from datetime import datetime, timezone

BATCH_SIZE = 5


def iso_week(now: datetime | None = None) -> str:
    """``YYYY-Www`` for ``now`` (UTC)."""
    now = now or datetime.now(timezone.utc)
    year, week, _ = now.isocalendar()
    return f"{year}-W{week:02d}"


def pick_week(db=None, now: datetime | None = None) -> dict:
    """Write this week's picks if none exist yet; return the week and its ids.

    Daemon handler for ``lesson-review-batch``. Idempotent within a week.
    """
    if db is None:
        from okuro.db import get_db

        db = get_db()
    week = iso_week(now)
    existing = db.fetchall(
        "SELECT lesson_id FROM lesson_review_picks WHERE week = ? ORDER BY rank",
        (week,),
    )
    if existing:
        return {"week": week, "picked": [r["lesson_id"] for r in existing], "new": False}

    candidates = db.fetchall(
        """
        SELECT id, lesson_class, target_surface, target_ref
        FROM distill_lessons
        WHERE status = 'candidate' AND approved_at IS NULL
        ORDER BY independent_runs DESC, corroboration_count DESC, id
        """
    )
    seen: set[tuple] = set()
    picked: list[int] = []
    for r in candidates:
        key = (r["lesson_class"], r["target_surface"], r["target_ref"])
        if key in seen:
            continue
        seen.add(key)
        picked.append(int(r["id"]))
        if len(picked) == BATCH_SIZE:
            break

    if picked:
        with db.write():
            for rank, lesson_id in enumerate(picked, start=1):
                db.execute(
                    "INSERT OR IGNORE INTO lesson_review_picks (week, lesson_id, rank) "
                    "VALUES (?, ?, ?)",
                    (week, lesson_id, rank),
                )
    return {"week": week, "picked": picked, "new": bool(picked)}


def current_picks(db, now: datetime | None = None) -> list[dict]:
    """This week's picks still waiting on a decision, best-ranked first."""
    return [
        dict(r)
        for r in db.fetchall(
            """
            SELECT p.week, p.rank, p.picked_at, l.id, l.lesson_text,
                   l.lesson_class, l.target_surface, l.target_ref,
                   l.corroboration_count, l.independent_runs
            FROM lesson_review_picks p
            JOIN distill_lessons l ON l.id = p.lesson_id
            WHERE p.week = ? AND l.status = 'candidate' AND l.approved_at IS NULL
            ORDER BY p.rank
            """,
            (iso_week(now),),
        )
    ]
