# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The ONE read shape of a durable job for the HTTP API and the MCP
#          job_status / job_result fallback: {id, kind, label, status,
#          outcome, progress, result?, error?, reason, not_before,
#          started_at, ended_at}. Live rows are refreshed from their unit
#          first (runner.state), progress comes through the kind's reader,
#          outcome from the result file (ok|noop|skipped|partial|failed).
# index: outcome_of | read_result | job_view | list_views
# AGENT_HEADER_END -->
"""What a caller sees of a job in the ``jobs`` table."""

from __future__ import annotations

import json
from typing import Optional

from okuro.jobs import store as S


def read_result(job: dict) -> Optional[dict]:
    """The job's result JSON (settled jobs only), or None."""
    path = job.get("result_path")
    if not path or job.get("state") not in S.SETTLED:
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def outcome_of(job: dict, result: Optional[dict]) -> Optional[str]:
    """ok|noop|skipped|partial|failed once settled; None while it runs.
    A kind that writes no ``outcome`` maps done -> ok. Cancelled is
    ``skipped`` (it could not finish; nothing failed)."""
    state = job.get("state")
    if state not in S.SETTLED:
        return None
    if state == S.CANCELLED:
        return "skipped"
    if state == S.FAILED:
        return "failed"
    return str((result or {}).get("outcome") or "ok")


def job_view(job_id: str, *, refresh: bool = True, with_result: bool = True) -> Optional[dict]:
    """One job, or None when there is no such row."""
    from okuro.jobs import progress, runner

    r = runner.runner()
    job = (r.state(job_id) if refresh else r.store.get(job_id)) or None
    if not job:
        return None
    result = read_result(job)
    out = {"id": job["id"], "kind": job["kind"],
           "label": (job.get("args") or {}).get("label") or job["kind"],
           "status": job["state"], "outcome": outcome_of(job, result),
           "progress": progress.read(job["kind"], job["id"]),
           "reason": job.get("reason"), "not_before": job.get("not_before"),
           "attempts": job.get("attempts"), "created_at": job.get("created_at"),
           "started_at": job.get("started_at"), "ended_at": job.get("finished_at")}
    if result is not None:
        if with_result:
            out["result"] = result
        if result.get("summary"):
            out["summary"] = result["summary"]
    if out["outcome"] in ("failed", "skipped"):
        out["error"] = (result or {}).get("error") or job.get("reason")
    return out


def list_views(kind: Optional[str] = None, limit: int = 20) -> list[dict]:
    """Newest first; live rows refreshed, results left out (fetch one by id)."""
    from okuro.jobs import runner

    limit = max(1, min(int(limit or 20), 200))
    rows = runner.runner().store.list(None, limit=limit if not kind else 1000)
    out = []
    for job in rows:
        if kind and job.get("kind") != kind:
            continue
        v = job_view(job["id"], refresh=job.get("state") not in S.SETTLED, with_result=False)
        if v:
            out.append(v)
        if len(out) >= limit:
            break
    return out


__all__ = ["job_view", "list_views", "outcome_of", "read_result"]
