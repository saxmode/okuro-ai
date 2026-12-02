# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Subscription budget overview for the cloud CLIs okuro routes to —
#          how much of each plan window is used, when it resets, whether the
#          current pace runs out before the reset. Polled by the daemon
#          (task provider-quota), read by the bridge_quota MCP tool and the
#          WORK › BRIDGE page.
# index:
#   def cycle_forecast (long windows: cycle-to-date average pace — pure)
#   def forecast   (short windows: pace over recent samples — pure)
#   def poll       (read every provider, store, alert; daemon handler)
#   def snapshot   (last stored readings + forecasts; optional live refresh)
#   def history    (samples per provider window for the charts)
#   def main       (daemon entry point)
# AGENT_HEADER_END -->
"""Provider subscription quota.

Data flow::

    sources.read_all()  ->  store.record()  ->  snapshot() / history()
                                  \\->  alerts (okuro reminders)

Alerts: one reminder per window cycle when usage crosses ``ALERT_LEVELS``,
and one when the forecast says the window runs out before it resets.
Short windows (< 1 day) only alert at the top level — a 5-hour session
filling up is routine; a weekly window filling up is a planning fact.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from okuro.bridge.quota import sources, store

log = logging.getLogger("okuro.bridge.quota")

#: (level %, applies to short windows too)
ALERT_LEVELS = [(80, False), (95, True)]
SHORT_WINDOW_S = 86400
#: Fewer points or less span than this and the pace is noise.
FORECAST_MIN_POINTS = 3
FORECAST_MIN_SPAN_S = 1800.0
#: The cycle average needs this much of the window behind it, or the first
#: hour's burst would read as the whole week's pace.
CYCLE_MIN_ELAPSED_S = 6 * 3600.0
#: A reading older than this gets no forecast: codex reports only when it
#: runs, and a week-old 30 % says nothing about the pace since.
FORECAST_MAX_AGE_S = 3600.0


def cycle_forecast(used_pct: float, resets_at: Optional[float], window_s: Optional[int],
                   at: float) -> Optional[dict]:
    """Pace for a window of a day or longer: used so far / time since the
    cycle began (``resets_at - window_s``) — the way the plan limit itself
    counts. One heavy evening moves it a little, not to a Monday deadline.
    ``at`` is when ``used_pct`` was observed. Pure."""
    if not resets_at or not window_s or used_pct <= 0:
        return None
    elapsed = at - (resets_at - window_s)
    if elapsed < CYCLE_MIN_ELAPSED_S:
        return None
    rate_h = used_pct / (elapsed / 3600)
    eta = at + (100 - used_pct) / rate_h * 3600 if used_pct < 100 else at
    return {"pct_per_hour": round(rate_h, 2), "full_at": eta,
            "runs_out_first": eta < resets_at, "method": "cycle_average"}


def forecast(points: list[tuple[float, float]], used_pct: float, resets_at: Optional[float],
             now: Optional[float] = None) -> Optional[dict]:
    """Pace from the samples of the CURRENT cycle (oldest first, (at, pct)):
    percent per hour and when it reaches 100 %. ``runs_out_first`` is True
    when that comes before the reset. None when there is too little data or
    usage is flat. Pure."""
    now = now or time.time()
    if len(points) < FORECAST_MIN_POINTS:
        return None
    t0, p0 = points[0]
    t1, p1 = points[-1]
    if t1 - t0 < FORECAST_MIN_SPAN_S or p1 <= p0:
        return None
    rate_h = (p1 - p0) / ((t1 - t0) / 3600)
    eta = t1 + (100 - used_pct) / rate_h * 3600 if used_pct < 100 else t1
    return {"pct_per_hour": round(rate_h, 2), "full_at": eta,
            "runs_out_first": bool(resets_at and eta < resets_at), "method": "recent_samples"}


def _cycle_points(provider: str, window: dict, path: Optional[Path]) -> list[tuple[float, float]]:
    """Samples since the window last reset: same resets_at, or — for a
    rolling window whose resets_at drifts — the samples after the last drop."""
    span = window.get("window_s") or 7 * 86400
    rows = [r for r in store.samples(time.time() - span, provider=provider, path=path)
            if r["window"] == window["window"]]
    pts: list[tuple[float, float]] = []
    for r in rows:
        if pts and r["used_pct"] < pts[-1][1]:
            pts = []                                   # a reset happened here
        pts.append((r["at"], r["used_pct"]))
    return pts


def _when(ts: Optional[float]) -> str:
    if not ts:
        return "unknown"
    return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone().strftime("%a %H:%M")


def _alert(reading: dict, window: dict, fc: Optional[dict], path: Optional[Path]) -> list[str]:
    fired = []
    # Stable within one cycle. ROUNDED to the hour, not floored: providers
    # report a reset time that drifts by a minute between polls ("Thu 23:00"
    # then "Thu 22:59"), and a floor turns that drift into a new cycle — every
    # alert fired twice (measured 2026-10-05/06: 95% x2, pace x2).
    cycle = round(float(window.get("resets_at") or 0) / 3600)
    short = (window.get("window_s") or SHORT_WINDOW_S) < SHORT_WINDOW_S
    used = window["used_pct"]
    texts = []
    from okuro.notify import templates as T

    for level, for_short in ALERT_LEVELS:
        if used >= level and (for_short or not short) and \
                store.claim_alert(reading["provider"], window["window"], cycle, level, path):
            n = T.quota_used(reading["label"], window["label"], used, _when(window.get("resets_at")))
            texts.append((n, 4 if level >= 95 else 3))
    if fc and fc["runs_out_first"] and not short and \
            store.claim_alert(reading["provider"], window["window"], cycle, 0, path):
        n = T.quota_pace(reading["label"], window["label"], _when(fc["full_at"]),
                         _when(window.get("resets_at")))
        texts.append((n, 3))
    for notice, urgency in texts:
        what = notice.headline
        try:
            from okuro.sense.reminders.engine import create_reminder

            create_reminder(what, datetime.now(timezone.utc), urgency=urgency, source="system",
                            context={"kind": "provider-quota", "provider": reading["provider"],
                                     "window": window["window"], "audience": "owner",
                                     "notice": notice.to_dict()})
            fired.append(what)
        except Exception:  # noqa: BLE001 — an alert must never break the poll
            log.exception("quota alert failed: %s", what)
    return fired


def _with_forecasts(reading: dict, path: Optional[Path]) -> dict:
    out = dict(reading, windows=[])
    now = time.time()
    for w in reading.get("windows") or []:
        if w.get("resets_at") and w["resets_at"] < now:
            # observed before a reset that has since passed (codex between
            # runs): the window is fresh again, the old number is history
            out["windows"].append(dict(w, used_pct=0.0, resets_at=None, reset_passed=True,
                                       forecast=None))
            continue
        if now - (reading.get("observed_at") or now) > FORECAST_MAX_AGE_S:
            fc = None
        elif (w.get("window_s") or 0) >= SHORT_WINDOW_S:
            fc = cycle_forecast(w["used_pct"], w.get("resets_at"), w.get("window_s"),
                                reading.get("observed_at") or now)
        else:
            fc = forecast(_cycle_points(reading["provider"], w, path), w["used_pct"],
                          w.get("resets_at"))
        out["windows"].append(dict(w, forecast=fc))
    return out


def poll(path: Optional[Path] = None, alerts: bool = True) -> dict:
    """Read every provider, store the readings, fire due alerts."""
    readings = sources.read_all()
    store.record(readings, path)
    fired: list[str] = []
    for r in readings:
        if r["state"] != "ok":
            continue
        for w in _with_forecasts(r, path)["windows"]:
            if alerts:
                fired += _alert(r, w, w.get("forecast"), path)
    store.prune(path)
    return {"at": time.time(), "providers": {r["provider"]: r["state"] for r in readings},
            "errors": {r["provider"]: r.get("error") for r in readings
                       if r["state"] == "error"},
            "alerts": fired}


def snapshot(refresh: bool = False, include_absent: bool = False,
             path: Optional[Path] = None) -> dict:
    """The overview: last reading per provider with forecasts. ``refresh``
    polls first (alerts included). Providers the user has no login for are
    left out unless ``include_absent``."""
    if refresh:
        poll(path)
    latest = store.latest(path)
    if not latest:
        poll(path)
        latest = store.latest(path)
    order = list(sources.READERS)
    providers = [_with_forecasts(r, path) for r in
                 sorted(latest.values(), key=lambda r: order.index(r["provider"])
                        if r["provider"] in order else 99)
                 if include_absent or r.get("state") != "absent"]
    return {"at": time.time(), "providers": providers}


def history(hours: float = 168, provider: Optional[str] = None,
            path: Optional[Path] = None) -> dict:
    """Samples per (provider, window), oldest first — the charts' series."""
    since = time.time() - hours * 3600
    series: dict[str, dict] = {}
    for r in store.samples(since, provider=provider, path=path):
        s = series.setdefault(f"{r['provider']}/{r['window']}",
                              {"provider": r["provider"], "window": r["window"], "points": []})
        s["points"].append([r["at"], r["used_pct"]])
    return {"since": since, "series": list(series.values())}


def main() -> None:
    """Daemon handler (task ``provider-quota``).

    A reader in ``error`` is stored (the quota UI shows it) but its alerts are
    not evaluated — so the run is partial, or skipped when no provider could
    be read (okuro.system.job_status). ``absent`` / ``unavailable`` stay
    no-ops: the owner's set-up and the provider's terms are not a fault.
    """
    from okuro.system.job_status import finish

    result = poll()
    log.info("provider-quota: %s alerts=%d", result["providers"], len(result["alerts"]))
    states = result["providers"]
    errors = [f"{p}: {result.get('errors', {}).get(p) or 'unreadable'}"
              for p, st in states.items() if st == "error"]
    finish(sum(1 for st in states.values() if st == "ok"), len(errors),
           "quota readers", why="; ".join(errors)[:300])


__all__ = ["forecast", "history", "main", "poll", "snapshot"]
