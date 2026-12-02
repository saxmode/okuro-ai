# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Run a registered measurement: verify its pre-registration hash,
#   report blockers instead of skipping, execute, and write exactly one
#   evidence artifact. Also the status read the CLI and doctor share.
# index: RunResult | check_prereg | run_measurement | evidence_rows |
#   status_of | run_due | render_evidence
# AGENT_HEADER_END -->
"""The one path from a registered measurement to a stored result.

Three outcomes besides success, each loud:

* REFUSED — the pre-registration artifact is missing or its body no longer
  hashes to the pinned value. Running anyway would measure against a method
  someone may have edited after seeing a result.
* BLOCKED — a precondition is missing (an approval, an engine feature, a
  second recipient). The reasons are printed and the exit code says so; the
  doctor keeps flagging it. Nothing is skipped silently.
* FAILED — the runner raised. The traceback is reported, no evidence row is
  written, so a failed run cannot be mistaken for a clean one.

THE SINK IS ``artifact_write(kind="evidence", parent_id=<report>)`` AND
NOTHING ELSE. No new table: status is read back from the evidence rows
themselves (title prefix ``measure:<id> ·`` under the entry's report), so the
record of a run and the proof of it cannot disagree.
"""

from __future__ import annotations

import hashlib
import json
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

from okuro.measure.registry import Measurement, Outcome, RunContext, all_measurements, get

TITLE_PREFIX = "measure:"


@dataclass
class RunResult:
    measurement_id: str
    status: str  # ok | dry-run | blocked | refused | failed
    reasons: list[str] = field(default_factory=list)
    outcome: Optional[Outcome] = None
    evidence_id: Optional[str] = None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _fetch_default(artifact_id: str) -> Optional[dict]:
    from okuro.sense.artifacts import artifact_get

    return artifact_get(artifact_id)


def check_prereg(m: Measurement, fetch: Optional[Callable] = None) -> dict[str, Any]:
    """``{ok, reason, sha256, absent}`` — does the registered method still read as pinned?

    ``absent`` separates "not in this store" from "edited": the registry ships
    in the code, the pre-registrations live in the owner's brain, so on any
    other install every one of them is absent — not changed."""
    fetch = fetch or _fetch_default
    try:
        art = fetch(m.prereg_artifact_id)
    except Exception as e:  # noqa: BLE001 — an unreadable store is a refusal, not a crash
        return {"ok": False, "reason": f"pre-registration unreadable: {e}", "sha256": None,
                "absent": False}
    body = (art or {}).get("body") if isinstance(art, dict) else None
    if not body:
        return {"ok": False, "sha256": None, "absent": True,
                "reason": f"pre-registration {m.prereg_artifact_id} not found"}
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
    if digest != m.prereg_sha256:
        return {"ok": False, "sha256": digest, "absent": False,
                "reason": (f"pre-registration {m.prereg_artifact_id} changed after it "
                           f"was pinned (sha256 {digest[:12]} != {m.prereg_sha256[:12]})")}
    return {"ok": True, "reason": "", "sha256": digest, "absent": False}


def _code_version() -> str:
    try:
        from okuro.system.code_version import _repo_root, loaded_code_version

        sha = loaded_code_version() or "unknown"
        root = _repo_root()
        return f"{sha} ({root})" if root else sha
    except Exception:  # noqa: BLE001
        return "unknown"


def render_evidence(m: Measurement, outcome: Outcome, prereg: dict, now: datetime) -> str:
    head = [
        f"# {TITLE_PREFIX}{m.id} — {m.title}",
        "",
        "| Field | Value |",
        "|---|---|",
        f"| Question | {m.question} |",
        f"| Verdict | {outcome.verdict} |",
        f"| Pre-registration | {m.prereg_artifact_id} (sha256 {prereg['sha256'][:12]}, verified) |",
        f"| Code | {_code_version()} |",
        f"| Ran at | {now.strftime('%Y-%m-%dT%H:%M:%SZ')} |",
        f"| Command | `okuro measure run {m.id}` |",
        "",
        outcome.body.rstrip(),
        "",
        "## Data (JSON)",
        "",
        "```json",
        json.dumps(outcome.data, indent=1, sort_keys=True, default=str),
        "```",
    ]
    return "\n".join(head)


def run_measurement(
    measurement: Measurement | str,
    *,
    dry_run: bool = False,
    options: Optional[dict[str, str]] = None,
    now: Optional[datetime] = None,
    fetch: Optional[Callable] = None,
    write: Optional[Callable[..., str]] = None,
) -> RunResult:
    m = get(measurement) if isinstance(measurement, str) else measurement
    now = now or _now()

    prereg = check_prereg(m, fetch)
    if not prereg["ok"]:
        return RunResult(m.id, "refused", [prereg["reason"]])

    reasons = list(m.blocked_by() or [])
    if reasons:
        return RunResult(m.id, "blocked", reasons)

    ctx = RunContext(now=now, dry_run=dry_run, options=dict(options or {}))
    try:
        outcome = m.run(ctx)
    except Exception as e:  # noqa: BLE001 — reported, never swallowed
        return RunResult(m.id, "failed", [f"{type(e).__name__}: {e}",
                                          traceback.format_exc(limit=6)])
    if dry_run:
        return RunResult(m.id, "dry-run", [], outcome)

    if write is None:
        from okuro.sense.artifacts import artifact_write as write
    evidence_id = write(
        kind="evidence",
        title=f"{TITLE_PREFIX}{m.id} · {outcome.verdict[:100]} · {now.strftime('%Y-%m-%d')}",
        summary=outcome.summary,
        body=render_evidence(m, outcome, prereg, now),
        media_type="text/markdown",
        project="okuro",
        parent_id=m.report_id,
        created_by="okuro-measure",
        audience="user",
    )
    if not isinstance(evidence_id, str) or evidence_id.startswith("REJECTED"):
        return RunResult(m.id, "failed", [f"evidence write refused: {evidence_id}"], outcome)
    return RunResult(m.id, "ok", [], outcome, evidence_id)


def evidence_rows(m: Measurement, list_fn: Optional[Callable] = None) -> list[dict]:
    """This measurement's evidence rows, newest first."""
    if list_fn is None:
        from okuro.sense.artifacts import artifact_list as list_fn
    rows = list_fn(kind="evidence", parent_id=m.report_id, limit=500,
                   include_superseded=False) or []
    prefix = f"{TITLE_PREFIX}{m.id} ·"
    return [r for r in rows if str(r.get("title") or "").startswith(prefix)]


def _parse_ts(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        t = datetime.fromisoformat(str(value).replace("Z", "+00:00").replace(" ", "T"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def status_of(
    m: Measurement,
    *,
    now: Optional[datetime] = None,
    list_fn: Optional[Callable] = None,
    fetch: Optional[Callable] = None,
) -> dict[str, Any]:
    """``state`` is one of: absent · prereg-changed · blocked · never-run · overdue · fresh.

    ``absent``: the pre-registration is not in this store and nothing was ever
    measured — the measurement is not part of this install (every install but
    the owner's). Absent WITH stored evidence is still prereg-changed: the
    method was deleted after results were taken against it.

    Order matters: a changed pre-registration outranks everything, because
    every stored result was measured against the old method. A blocked
    measurement that has never run is reported as BLOCKED with its reasons —
    still a problem, but a different one from a runnable measurement nobody
    ran.
    """
    now = now or _now()
    prereg = check_prereg(m, fetch)
    try:
        rows = evidence_rows(m, list_fn)
    except Exception as e:  # noqa: BLE001 — an unreadable store reads as never-run, with why
        rows = []
        read_error = f"evidence unreadable: {e}"
    else:
        read_error = ""
    last = rows[0] if rows else None
    last_at = _parse_ts(last.get("created_at")) if last else None
    blockers = list(m.blocked_by() or [])

    if not prereg["ok"] and prereg.get("absent") and not last:
        state, reasons = "absent", [f"{prereg['reason']} — not part of this install"]
    elif not prereg["ok"]:
        state, reasons = "prereg-changed", [prereg["reason"]]
    elif not last and blockers:
        state, reasons = "blocked", blockers
    elif not last:
        state, reasons = "never-run", [read_error] if read_error else []
    elif m.cadence_days and last_at and now - last_at > timedelta(days=m.cadence_days):
        state, reasons = "overdue", [f"last run {last_at:%Y-%m-%d}, cadence {m.cadence_days} d"]
    else:
        state, reasons = "fresh", []
    return {
        "id": m.id,
        "state": state,
        "reasons": reasons,
        "blockers": blockers,
        "last_run_at": last_at.isoformat() if last_at else None,
        "evidence_id": last.get("id") if last else None,
        "runs": len(rows),
        "cadence_days": m.cadence_days,
    }


def run_due(*, now: Optional[datetime] = None, **kw: Any) -> list[RunResult]:
    """Run every recurring measurement that is never-run or overdue.

    Blocked and refused ones come back as results too — the recurring
    definition's summary line must say what did NOT run and why.
    """
    now = now or _now()
    results: list[RunResult] = []
    for m in all_measurements():
        if not m.cadence_days:
            continue
        st = status_of(m, now=now, list_fn=kw.get("list_fn"), fetch=kw.get("fetch"))
        if st["state"] in ("fresh", "absent"):
            continue
        results.append(run_measurement(m, now=now, fetch=kw.get("fetch"), write=kw.get("write")))
    return results


__all__ = ["RunResult", "check_prereg", "evidence_rows", "render_evidence",
           "run_due", "run_measurement", "status_of"]
