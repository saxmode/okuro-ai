# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Library watches — a scheduled discover run per project. suggest
#   mode briefs new matches that pass the quality gate (report artifact +
#   ONE inbox signal, nothing downloaded); auto mode also ingests the top
#   REVIEWED matches above a score threshold within max_items / max_mb. The hourly daemon task runs the
#   watches whose cron is due. A candidate is never briefed twice.
# index: thresholds | def watch_add | def watch_list | def watch_remove | def watch_run |
#        def due_watches | def run_due_watches | _brief | _render
# AGENT_HEADER_END -->
"""Watches.

Where the briefing goes: a ``report`` artifact (the full list — title,
source, why, size, candidate id) and ONE ``signals`` row (source
``proactive``, severity ``info``) that the inbox reducer surfaces. Not
``delivery_send``: a delivery renders an artifact FOR a person through an
LLM outline — a cost and a recipient this owner-facing notice does not have.

Idempotency: a briefed candidate gets ``briefed_at``; a watch only briefs
candidates with status ``new`` and no ``briefed_at``. Re-running a watch on
the same results briefs nothing and sends no signal.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Optional

from okuro.library.discover import run as runmod
from okuro.library.discover import store

log = logging.getLogger("okuro.library.discover.watch")

#: a suggest-mode briefing lists candidates at or above this score
SUGGEST_MIN_SCORE = 0.40
#: auto mode ingests only candidates at or above this score
AUTO_MIN_SCORE = 0.60
MODES = ("suggest", "auto")


def _valid_cron(cron: str) -> str:
    from croniter import croniter

    cron = " ".join((cron or "").split())
    if not cron or not croniter.is_valid(cron):
        raise ValueError(f"not a cron expression: {cron!r} (e.g. '0 6 * * 1' = Mondays 06:00)")
    return cron


def watch_add(project: str, cron: str = "0 6 * * 1", mode: str = "suggest",
              sources: Optional[list[str]] = None, max_items: int = 5, max_mb: int = 300) -> dict:
    if not runmod._project_exists(project):
        raise ValueError(f"no such project: {project!r}")
    if mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}")
    runmod._enabled_sources(sources)  # validates names
    if int(max_items) < 1 or int(max_mb) < 1:
        raise ValueError("max_items and max_mb must be at least 1")
    return store.insert_watch(project, _valid_cron(cron), mode, sources or None,
                              int(max_items), int(max_mb))


def watch_list(project: Optional[str] = None) -> list[dict]:
    return store.list_watches(project)


def watch_remove(watch_id: str) -> bool:
    return store.delete_watch(watch_id)


def _size(c: dict) -> str:
    n = c.get("byte_size")
    return f"{n / (1024 * 1024):.1f} MB" if n else "size unknown"


def _why(c: dict) -> str:
    w = c.get("why") or {}
    parts = [f"intent “{w.get('intent')}”"] if w.get("intent") else []
    if w.get("origin"):
        parts.append("from " + ", ".join(w["origin"]))
    parts.append(f"relevance {w.get('relevance', 0):.2f} ({w.get('relevance_method', '?')})")
    q = c.get("quality") or {}
    if c.get("tier"):
        bits = [c["tier"]] + [str(x) for x in (q.get("venue"),) if x]
        if q.get("cited_by_count") is not None:
            bits.append(f"{q['cited_by_count']} citations")
        parts.append(", ".join(bits))
    if w.get("covered_by"):
        parts.append(f"close to “{w['covered_by'].get('title')}”")
    return " · ".join(parts)


def _render(project: str, watch: dict, listed: list[dict], ingested: list[dict],
            failed: list[dict]) -> str:
    lines = [f"# New releases — {project} — {store.now()[:10]}", "",
             f"Watch `{watch['id']}` · mode {watch['mode']} · cron `{watch['cron']}`.", ""]
    if ingested:
        lines += [f"## Ingested ({len(ingested)})", "", "| Title | Source | Licence | Why | Size | Candidate |",
                  "|---|---|---|---|---|---|"]
        lines += [f"| {c['title']} | {c['source']} | {c.get('licence') or '?'} | {_why(c)} | {_size(c)} | {c['id']} |"
                  for c in ingested]
        lines.append("")
    if failed:
        lines += [f"## Could not ingest ({len(failed)})", ""]
        lines += [f"- {c['title']} · {c['source']} · {c.get('error') or 'failed'} · {c.get('url') or ''} · {c['id']}"
                  for c in failed]
        lines.append("")
    if listed:
        lines += [f"## Suggested ({len(listed)})", "", "| Title | Source | Licence | Score | Why | Size | Candidate |",
                  "|---|---|---|---|---|---|---|"]
        lines += [f"| [{c['title']}]({c.get('url') or ''}) | {c['source']} | {c.get('licence') or '?'} | "
                  f"{c['score']:.2f} | {_why(c)} | {_size(c)} | {c['id']} |" for c in listed]
    return "\n".join(lines) + "\n"


def _brief(project: str, watch: dict, listed: list[dict], ingested: list[dict],
           failed: list[dict]) -> dict:
    """Report artifact + one signal. Returns {artifact_id, signal_id, error?}."""
    out: dict = {"artifact_id": None, "signal_id": None}
    n = len(listed) + len(ingested)
    head = (f"{len(ingested)} new release(s) ingested for {project}" if watch["mode"] == "auto"
            else f"{n} new release(s) match {project}")
    try:
        from okuro.sense.artifacts import artifact_write_strict

        out["artifact_id"] = artifact_write_strict(
            kind="report", title=f"New releases — {project} — {store.now()[:10]}",
            summary=head + ": " + "; ".join(c["title"] for c in (ingested + listed)[:5]),
            body=_render(project, watch, listed, ingested, failed), project=project,
            created_by="okuro.library.discover.watch", confidence=0.7)
    except Exception as exc:  # noqa: BLE001
        log.warning("watch %s: briefing artifact not stored: %s", watch["id"], exc)
        out["error"] = f"report not stored: {exc}"
    try:
        from okuro.sense.signals import signal_add

        top = (ingested + listed)[:3]
        sig = signal_add(
            source="proactive", severity="info",
            summary=head + (": " + " · ".join(f"{c['title']} ({c['source']})" for c in top) if top else ""),
            source_ref=f"library-watch:{watch['id']}:{store.now()}",
            evidence={"source_kind": "project", "source_id": project,
                      "source_created_at": store.now(), "watch_id": watch["id"], "mode": watch["mode"],
                      "artifact_id": out["artifact_id"],
                      "candidate_ids": [c["id"] for c in ingested + listed],
                      "failed_ids": [c["id"] for c in failed]},
            suggested_action=("Open the report and ingest what fits: "
                              "POST /api/library/discover/candidates/<id>/ingest")
            if watch["mode"] == "suggest" else "Open the report to see what was added.",
        )
        out["signal_id"] = sig.get("id")
    except Exception as exc:  # noqa: BLE001
        log.warning("watch %s: briefing signal not sent: %s", watch["id"], exc)
        out["error"] = "; ".join(e for e in (out.get("error"), f"signal not sent: {exc}") if e)
    return out


def watch_run(watch_id: str) -> dict[str, Any]:
    """Run one watch now: discover, then brief (suggest) or ingest + brief (auto)."""
    watch = store.get_watch(watch_id)
    project = watch["project"]
    summary: dict[str, Any] = {"watch_id": watch_id, "mode": watch["mode"], "at": store.now()}
    try:
        res = runmod.discover(project, sources=watch.get("sources"))
    except Exception as exc:  # noqa: BLE001 — a failed run is recorded, not raised
        summary.update(status="failed", error=str(exc))
        store.finish_watch(watch_id, summary)
        return summary
    # res["candidates"] already passes the quality gate (library.quality.min_tier);
    # auto mode narrows it to reviewed whatever the gate says — a preprint is
    # never downloaded unasked
    fresh = [c for c in res["candidates"] if c["status"] == "new" and not c.get("briefed_at")]
    fresh.sort(key=lambda c: -c["score"])
    listed: list[dict] = []
    ingested: list[dict] = []
    failed: list[dict] = []
    if watch["mode"] == "suggest":
        listed = [c for c in fresh if c["score"] >= SUGGEST_MIN_SCORE][: watch["max_items"]]
    else:
        budget = watch["max_mb"] * 1024 * 1024
        used = 0
        for c in fresh:
            if c.get("tier") != "reviewed":
                continue
            if c["score"] < AUTO_MIN_SCORE or len(ingested) >= watch["max_items"]:
                break
            if c.get("byte_size") and used + c["byte_size"] > budget:
                continue
            try:
                row = runmod.fetch_and_ingest(c["id"], project=project)
            except Exception as exc:  # noqa: BLE001
                failed.append({**c, "error": f"{type(exc).__name__}: {str(exc)[:200]}"})
                continue
            used += int(row.get("byte_size") or 0)
            ingested.append({**row["candidate"], "byte_size": row.get("byte_size")})
            if used >= budget:
                break
        summary["mb_used"] = round(used / (1024 * 1024), 1)
    briefed = ingested + listed + failed
    if ingested or listed or failed:
        summary.update(_brief(project, watch, listed, ingested, failed))
        store.mark_briefed(c["id"] for c in briefed)
    summary.update({
        "status": "ok" if not res["errors"] else "partial",
        "found": len(res["candidates"]), "new": len(fresh),
        "briefed": len(briefed), "ingested": len(ingested), "failed": len(failed),
        "dropped": res["dropped"], "errors": res["errors"], "llm_calls": res["llm_calls"],
        "tier_counts": res.get("tier_counts"),
        "candidate_ids": [c["id"] for c in briefed],
    })
    store.finish_watch(watch_id, summary)
    return summary


def due_watches(now: Optional[datetime] = None) -> list[dict]:
    """Enabled watches with a cron fire time in (last_run_at or created_at, now]."""
    from croniter import croniter

    now = now or datetime.now(timezone.utc)
    out = []
    for w in store.list_watches(enabled_only=True):
        since = w.get("last_run_at") or w.get("created_at")
        try:
            start = datetime.strptime(since, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
            nxt = croniter(w["cron"], start).get_next(datetime)
        except Exception as exc:  # noqa: BLE001 — a bad row must not stop the others
            log.warning("watch %s: cannot schedule: %s", w["id"], exc)
            continue
        if nxt <= now:
            out.append(w)
    return out


def run_due_watches(now: Optional[datetime] = None) -> dict:
    """Daemon task ``library-watch``: run every due watch. Reports through
    okuro.system.job_status: nothing due → noop; some failed → partial."""
    from okuro.system.job_status import finish, noop

    due = due_watches(now)
    if not due:
        return noop("no library watch is due")
    done, failed, first_error = 0, 0, ""
    results = []
    for w in due:
        r = watch_run(w["id"])
        results.append({"watch_id": w["id"], "status": r.get("status"), "briefed": r.get("briefed", 0)})
        if r.get("status") == "failed":
            failed += 1
            first_error = first_error or str(r.get("error"))
        else:
            done += 1
    finish(done, failed, "library watches", why=first_error)
    return {"watches": results, "ran": done}


__all__ = ["watch_add", "watch_list", "watch_remove", "watch_run", "due_watches",
           "run_due_watches", "SUGGEST_MIN_SCORE", "AUTO_MIN_SCORE"]
