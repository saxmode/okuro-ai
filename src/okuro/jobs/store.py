# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The `jobs` table (migration 182) — insert, read, compare-and-set state.
#          Store ownership: make_jobs = Make runs (pid-owned, media/make.py);
#          jobs = orchestrator / onboarding long steps (unit-owned, here).
# index: STATES / ACTIVE / SETTLED | def jobs_dir | class JobStore
# AGENT_HEADER_END -->
"""Durable rows for :mod:`okuro.jobs`.

Every write is a single statement or a compare-and-set
(``UPDATE … WHERE state IN (…)``) so two reconcilers — the API's loop and a
CLI ``okuro jobs reconcile`` — cannot both launch or settle one job.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable, Optional

QUEUED, RUNNING, WAITING_GPU = "queued", "running", "waiting_gpu"
DONE, FAILED, CANCELLED, REQUEUED = "done", "failed", "cancelled", "requeued"
STATES = (QUEUED, RUNNING, WAITING_GPU, DONE, FAILED, CANCELLED, REQUEUED)
#: a unit exists (or should): liveness comes from systemd
LIVE = (RUNNING, WAITING_GPU)
#: waiting for a launch
PENDING = (QUEUED, REQUEUED)
SETTLED = (DONE, FAILED, CANCELLED)

_MIGRATION = Path(__file__).resolve().parents[1] / "db" / "migrations" / "182_jobs.sql"


def jobs_dir() -> Path:
    """``<okuro home>/jobs`` — logs and exit-code files (OKURO_HOME honoured)."""
    from okuro.db.engine import okuro_home

    return okuro_home() / "jobs"


def _schema_statements() -> list[str]:
    """The migration's statements (all IF NOT EXISTS): one schema source."""
    text = "\n".join(line for line in _MIGRATION.read_text().splitlines()
                     if not line.lstrip().startswith("--"))
    return [s.strip() for s in text.split(";") if s.strip()]


class JobStore:
    def __init__(self, db: Any = None):
        self._db = db
        self._ready = False

    def db(self):
        if self._db is None:
            from okuro.db import get_db

            self._db = get_db()
        if not self._ready:
            for stmt in _schema_statements():
                self._db.execute(stmt)
            self._ready = True
        return self._db

    # ---- read ------------------------------------------------------------
    def get(self, job_id: str) -> Optional[dict]:
        row = self.db().fetchone("SELECT * FROM jobs WHERE id=?", (job_id,))
        return _decode(row) if row else None

    def list(self, states: Optional[Iterable[str]] = None, limit: int = 50) -> list[dict]:
        if states:
            st = tuple(states)
            rows = self.db().fetchall(
                f"SELECT * FROM jobs WHERE state IN ({','.join('?' * len(st))}) "
                "ORDER BY created_at DESC, rowid DESC LIMIT ?", (*st, int(limit)))
        else:
            rows = self.db().fetchall("SELECT * FROM jobs ORDER BY created_at DESC, rowid DESC LIMIT ?",
                                      (int(limit),))
        return [_decode(r) for r in rows]

    # ---- write -----------------------------------------------------------
    def insert(self, row: dict) -> None:
        cols = list(row)
        vals = [json.dumps(v) if k == "args" else v for k, v in row.items()]
        self.db().execute(f"INSERT INTO jobs ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                          tuple(vals))

    def transition(self, job_id: str, from_states: Iterable[str], **fields) -> bool:
        """Compare-and-set: apply ``fields`` only while the job is in one of
        ``from_states``. True when this caller won."""
        st = tuple(from_states)
        sets = ", ".join(f"{k}=?" for k in fields)
        cur = self.db().execute(
            f"UPDATE jobs SET {sets} WHERE id=? AND state IN ({','.join('?' * len(st))})",
            (*fields.values(), job_id, *st))
        return (cur.rowcount or 0) > 0


def _decode(row) -> dict:
    d = dict(row)
    try:
        d["args"] = json.loads(d.get("args") or "{}")
    except (TypeError, ValueError):
        d["args"] = {}
    return d


__all__ = ["CANCELLED", "DONE", "FAILED", "JobStore", "LIVE", "PENDING", "QUEUED", "REQUEUED",
           "RUNNING", "SETTLED", "STATES", "WAITING_GPU", "jobs_dir"]
