# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Fair admission (P5) — what the GPU owner does when a lease request
#          is blocked by USER PROGRAMS (software outside okuro: Blender, a
#          video editor, a game). okuro never stops them. DAY: the request
#          keeps waiting and the owner gets ONE alert per blocked job (re-sent
#          with backoff, "resolved" when it starts). NIGHT: a scheduled
#          (background) request is skipped at once with the reason; an
#          interactive one waits and alerts as by day. Every decision is logged.
#          Also (slotline step 4): a request kept waiting RECLAIM_WAIT_S behind
#          a holder okuro may not release (a door WebSocket open, a runtime
#          okuro does not manage, a stalled release) — ONE owner item naming
#          it, the stop on okuro's GPU page only for okuro's own runtime;
#          okuro never stops it by itself.
# index:
#   config           def policy_config (gpu.policy) / def in_window
#   text             def blocked_text (one line from the broker's explain)
#   http             def request_priority / PRIORITY_HEADER / SKIPPED_HEADER (the doors' wire)
#   class AdmissionPolicy   decide / granted / ended / is_night
#   record           every decision goes to ``sink`` (the GPU owner: gpu_events kinds
#                    blocked · alerted · skipped · resolved · gave_up)
# AGENT_HEADER_END -->
"""Fair admission: wait and alert by day, skip scheduled jobs at night.

Config (``conventions.gpu.policy``; every key optional)::

    gpu:
      policy:
        night: {start: "01:30", end: "09:00"}   # local time; false = no night rule
        tz: Europe/Zurich                       # default: the system's local zone
        alert:
          after_s: 30                           # blocked this long before the first alert
          backoff_s: [900, 3600, 14400]         # then again after these (last one repeats)

Who decides "scheduled": the request's priority. ``background`` (the default
of ``okuro gpu run`` / ``okuro gpu lease`` / the lease API, GASO-protocol
clients without ``katana``) is a scheduled job; ``interactive`` (runtime
doors, the serving door, okuro Studio, ``--priority interactive``) is the
owner at the keyboard — it waits and alerts by night too.

Only a request blocked by user programs is alerted or skipped: one that waits
behind okuro's own leases, the queue or a load in progress waits as before
(those end on their own) — unless the broker names holders it may NOT release
that kept it waiting ``RECLAIM_WAIT_S`` (``explain["held"]``, step 4): then
the owner gets the same ONE item per job (same key, backoff, "resolved" when it
starts), never a skip. The broker builds the reason (``explain``) — this
module only decides and speaks.
"""

from __future__ import annotations

import contextlib
import contextvars
import logging
import threading
import time
from datetime import datetime
from typing import Callable, Optional

from okuro.notify import templates as T
from okuro.resolve import coerce

log = logging.getLogger("okuro.inference.gpu_policy")

WAIT, SKIP = "wait", "skip"
USER_PROGRAMS = "user_programs"
NIGHT_START, NIGHT_END = "01:30", "09:00"
ALERT_AFTER_S = 30.0
BACKOFF_S = (900.0, 3600.0, 14400.0)
#: A job skipped again within this window is logged, not announced again.
SKIP_NOTIFY_EVERY_S = 3600.0
#: Blocked-job state forgotten after this long without a decision (a waiter
#: that died without ``ended``).
_STALE_S = 6 * 3600.0


def _conv(key: str, default=None, conv: Optional[dict] = None):
    from okuro.inference.gpu_governor import _conv as conv_get

    return conv_get(key, default, conv)


def _hhmm(raw, default: str) -> tuple[int, int]:
    try:
        h, m = str(raw or default).strip().split(":")
        h, m = int(h), int(m)
        if 0 <= h < 24 and 0 <= m < 60:
            return h, m
    except (TypeError, ValueError):
        pass
    h, m = default.split(":")
    return int(h), int(m)


def policy_config(conv: Optional[dict] = None) -> dict:
    """``gpu.policy`` → ``{night: (start, end) | None, tz, after_s, backoff_s}``."""
    raw = _conv("gpu.policy", None, conv) or {}
    raw = raw if isinstance(raw, dict) else {}
    night_raw = raw.get("night", {})
    night = None
    if night_raw is not False and night_raw is not None:
        nr = night_raw if isinstance(night_raw, dict) else {}
        night = (_hhmm(nr.get("start"), NIGHT_START), _hhmm(nr.get("end"), NIGHT_END))
    alert = raw.get("alert") if isinstance(raw.get("alert"), dict) else {}
    backoff = alert.get("backoff_s", BACKOFF_S)
    try:
        backoff = tuple(max(60.0, float(x)) for x in backoff) or BACKOFF_S
    except (TypeError, ValueError):
        backoff = BACKOFF_S
    return {"night": night, "tz": str(raw.get("tz") or "") or None,
            "after_s": max(0.0, float(alert.get("after_s", ALERT_AFTER_S))),
            "backoff_s": backoff}


def in_window(hm: tuple[int, int], start: tuple[int, int], end: tuple[int, int]) -> bool:
    """``start <= hm < end``, wrapping past midnight when ``end <= start``."""
    if start == end:
        return False
    if start < end:
        return start <= hm < end
    return hm >= start or hm < end


def _fmt_hm(hm: tuple[int, int]) -> str:
    return f"{hm[0]:02d}:{hm[1]:02d}"


#: The doors' wire for P5 (runtime doors and the serving door alike): a
#: scheduled caller sends ``X-Okuro-Priority: background``; a request the night
#: rule skipped is answered 503 with ``X-Okuro-Skipped: 1`` and no Retry-After.
PRIORITY_HEADER = "x-okuro-priority"
SKIPPED_HEADER = "x-okuro-skipped"


#: QUIET (owner 2026-11-24, Studio "Run tonight", route B): a scheduled request
#: that WAITS like an interactive one but never alerts and is never skipped —
#: served after the owner's live work, like ``background``.
INTERACTIVE, BACKGROUND, QUIET = "interactive", "background", "quiet"
#: the priorities of scheduled work (never the owner at the keyboard)
SCHEDULED = (BACKGROUND, QUIET)


def request_priority(headers) -> str:
    """``background`` / ``quiet`` when the request's headers say so
    (``X-Okuro-Priority``), else ``interactive`` (no header = the owner at the
    keyboard). ``headers``: (name, value) pairs, bytes or str (h11, ASGI raw headers)."""
    for k, v in headers or ():
        k = k.decode("latin-1") if isinstance(k, bytes) else str(k)
        if k.lower() == PRIORITY_HEADER:
            v = (v.decode("latin-1") if isinstance(v, bytes) else str(v)).strip().lower()
            # an unknown value is served as the owner's live work — logged once,
            # because a misspelt scheduled priority would jump the queue
            return coerce(v, (INTERACTIVE, *SCHEDULED), INTERACTIVE,
                          what="gpu.request_priority")
    return INTERACTIVE


#: the priority of the work running in this context (a Make job's), read by
#: every client that calls a GPU door (comfy.py) — one seam, no argument
#: threaded through each call
_JOB_PRIORITY: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "okuro_job_priority", default=None)


@contextlib.contextmanager
def job_priority(priority: Optional[str]):
    """The GPU calls made in this block carry ``priority`` (``quiet`` /
    ``background``); anything else, or None, leaves them interactive."""
    token = _JOB_PRIORITY.set(priority if priority in SCHEDULED else None)
    try:
        yield
    finally:
        _JOB_PRIORITY.reset(token)


def priority_headers() -> dict:
    """``{X-Okuro-Priority: <p>}`` inside :func:`job_priority` of a scheduled
    priority, else ``{}`` (interactive needs no header)."""
    p = _JOB_PRIORITY.get()
    return {"X-Okuro-Priority": p} if p in SCHEDULED else {}


def blocked_text(explain: dict) -> str:
    """One line for a person: what the job needs, what is free, who holds it."""
    return str((explain or {}).get("text") or "the GPU is busy")


class AdmissionPolicy:
    """Day/night decisions for blocked lease requests (one per GPU owner)."""

    def __init__(self, *, night: Optional[tuple] = ((1, 30), (9, 0)), tz: Optional[str] = None,
                 notifier: Optional[Callable[[object, dict], list]] = None,
                 clock: Optional[Callable[[], float]] = None, after_s: float = ALERT_AFTER_S,
                 backoff_s: tuple = BACKOFF_S, sink: Optional[Callable[[dict], None]] = None,
                 skip_notify_every_s: float = SKIP_NOTIFY_EVERY_S):
        self.night = night
        self.tz = tz
        #: ``notifier(notice, context)`` → delivery rows (GpuService: okuro.notify)
        self._notify = notifier or (lambda notice, ctx: [])
        self._clock = clock or time.time
        self.after_s = float(after_s)
        self.backoff_s = tuple(float(x) for x in backoff_s) or BACKOFF_S
        #: ``sink(event)`` records each decision: ``{event, job, gpu, need_gb,
        #: free_gb, text, explain?}`` (GpuService: gpu_events + the user-program log)
        self._sink = sink
        self.skip_notify_every_s = float(skip_notify_every_s)
        self._lock = threading.Lock()
        #: job → {since, alerts, next_at, gpu, text, seen}
        self._blocked: dict[str, dict] = {}
        self._skip_sent: dict[str, float] = {}

    @classmethod
    def from_config(cls, conv: Optional[dict] = None, *, notifier=None, **kw) -> "AdmissionPolicy":
        cfg = policy_config(conv)
        return cls(night=cfg["night"], tz=cfg["tz"], notifier=notifier, after_s=cfg["after_s"],
                   backoff_s=cfg["backoff_s"], **kw)

    # ---- time ------------------------------------------------------------
    def _local(self, ts: float) -> datetime:
        if self.tz:
            try:
                from zoneinfo import ZoneInfo

                return datetime.fromtimestamp(ts, ZoneInfo(self.tz))
            except Exception:  # noqa: BLE001 — an unknown zone falls back to local time
                log.warning("gpu.policy.tz %r unknown — using local time", self.tz)
        return datetime.fromtimestamp(ts).astimezone()

    def is_night(self, ts: Optional[float] = None) -> bool:
        if not self.night:
            return False
        t = self._local(self._clock() if ts is None else ts)
        return in_window((t.hour, t.minute), self.night[0], self.night[1])

    def night_label(self) -> str:
        if not self.night:
            return "no night rule"
        return f"{_fmt_hm(self.night[0])}–{_fmt_hm(self.night[1])}"

    # ---- decisions ---------------------------------------------------------
    def decide(self, *, job: str, priority: str, explain: dict, waited_s: float = 0.0,
               can_wait: bool = True) -> str:
        """A request for ``job`` was not granted this round. Returns
        :data:`SKIP` (night, scheduled job, blocked by user programs) or
        :data:`WAIT`; sends the day alert when it is due. A QUIET request
        always waits and never alerts, day or night (owner 2026-11-24)."""
        if priority == QUIET:
            log.info("gpu policy: %s waits quietly (%s)", job, blocked_text(explain))
            return WAIT
        if (explain or {}).get("blocked_by") != USER_PROGRAMS:
            held = list((explain or {}).get("held") or [])
            if held and can_wait:
                self._alert(job, priority, explain, waited_s, after_s=0.0, first="held",
                            build=lambda st, n: T.gpu_held(job, explain, since=st["since"],
                                                           reminder=n, tz=self.tz))
            return WAIT
        now = self._clock()
        text = blocked_text(explain)
        gpu = explain.get("gpu")
        if priority != INTERACTIVE and self.is_night(now):
            self._skip(job, text, explain, now)
            return SKIP
        if not can_wait:
            return WAIT
        self._alert(job, priority, explain, waited_s, after_s=self.after_s, first="blocked",
                    build=lambda st, n: T.gpu_waiting(job, explain, since=st["since"], reminder=n,
                                                      tz=self.tz))
        return WAIT

    def _alert(self, job: str, priority: str, explain: dict, waited_s: float, *,
               after_s: float, first: str, build) -> None:
        """ONE owner item per blocked job (key ``gpu:blocked:<job>``): the
        first decision is logged as ``first`` (``blocked`` — user programs;
        ``held`` — a holder okuro may not release, step 4), the alert is sent
        once due (blocked ``after_s``), then again only after the backoff."""
        now = self._clock()
        text = blocked_text(explain)
        gpu = explain.get("gpu")
        with self._lock:
            self._forget_stale(now)
            st = self._blocked.get(job)
            if st is None:
                st = {"since": now - float(waited_s or 0.0), "alerts": 0, "next_at": 0.0,
                      "gpu": gpu, "text": text, "seen": now}
                self._blocked[job] = st
                self._log({"event": first, "job": job, "priority": priority, "text": text,
                           "explain": explain})
            st.update(seen=now, text=text, gpu=gpu)
            due = (now - st["since"] >= after_s) and now >= st["next_at"]
            if due:
                n = st["alerts"]
                st["alerts"] = n + 1
                st["next_at"] = now + self.backoff_s[min(n, len(self.backoff_s) - 1)]
        if due:
            self._send(build(st, n),
                       {"key": f"blocked:{job}", "event": "alerted", "job": job, "explain": explain},
                       event="alerted", job=job, text=text, explain=explain)

    def _skip(self, job: str, text: str, explain: dict, now: float) -> None:
        at = self._local(now).strftime("%H:%M")
        with self._lock:
            self._blocked.pop(job, None)
            last = self._skip_sent.get(job, 0.0)
            announce = now - last >= self.skip_notify_every_s
            if announce:
                self._skip_sent[job] = now
        body = (f"skipped {job} at {at}: {text}. Night rule ({self.night_label()}): "
                f"scheduled jobs do not wait.")
        if announce:
            self._send(T.gpu_skipped(job, explain, at=now, night=self.night_label(), tz=self.tz),
                       {"key": f"skipped:{job}", "event": "skipped", "job": job, "explain": explain},
                       event="skipped", job=job, text=body, explain=explain)
        else:
            self._log({"event": "skipped", "job": job, "text": body, "explain": explain,
                       "notified": "suppressed (announced within the hour)"})

    def skip_message(self, job: str, explain: dict) -> str:
        at = self._local(self._clock()).strftime("%H:%M")
        return (f"skipped {job} at {at}: {blocked_text(explain)} (night rule "
                f"{self.night_label()}: scheduled jobs do not wait)")

    def granted(self, job: str) -> None:
        """The job got its lease: a job that was alerted hears "resolved"."""
        with self._lock:
            st = self._blocked.pop(job, None)
        if st is None:
            return
        waited = max(0.0, self._clock() - st["since"])
        if st["alerts"]:
            self._send(T.gpu_started(job, gpu=st.get("gpu"), waited_s=waited),
                       {"key": f"blocked:{job}", "event": "resolved", "job": job},
                       event="resolved", job=job, text=f"started after {_minutes(waited)}",
                       gpu=st.get("gpu"))
        else:
            self._log({"event": "resolved", "job": job, "waited_s": round(waited, 1),
                       "gpu": st.get("gpu"), "text": f"started after {_minutes(waited)}",
                       "notified": "not alerted"})

    def ended(self, job: str, why: str) -> None:
        """The request stopped waiting without a lease (timeout, caller gone)."""
        with self._lock:
            st = self._blocked.pop(job, None)
        if st is None:
            return
        waited = max(0.0, self._clock() - st["since"])
        text = f"{job} stopped waiting after {_minutes(waited)} ({why}): {st.get('text')}"
        if st["alerts"]:
            self._send(T.gpu_gave_up(job, waited_s=waited, why=why, explain_text=str(st.get("text") or "")),
                       {"key": f"blocked:{job}", "event": "gave_up", "job": job},
                       event="gave_up", job=job, text=text, gpu=st.get("gpu"))
        else:
            self._log({"event": "gave_up", "job": job, "text": text, "gpu": st.get("gpu"),
                       "notified": "not alerted"})

    def blocked_jobs(self) -> list[dict]:
        with self._lock:
            return [dict(v, job=k) for k, v in self._blocked.items()]

    # ---- plumbing ------------------------------------------------------------
    def _forget_stale(self, now: float) -> None:
        for job in [j for j, st in self._blocked.items() if now - st["seen"] > _STALE_S]:
            self._blocked.pop(job, None)

    def _send(self, notice, context: dict, **event) -> None:
        """``notice`` (okuro.notify.Notice) → the notifier, and the decision log."""
        try:
            res = self._notify(notice, context)
        except Exception as exc:  # noqa: BLE001 — an alert never stops admission
            log.exception("admission notification failed")
            res = [{"status": "failed", "error": str(exc)}]
        log.info("%s — %s", notice.headline, notice.action)
        self._log(dict(event, title=notice.headline, body=notice.action, notified=res))

    def _log(self, event: dict) -> None:
        ex = event.get("explain") or {}
        row = dict(event, gpu=event.get("gpu", ex.get("gpu")), need_gb=ex.get("need_gb"),
                   free_gb=ex.get("free_gb"))
        if self._sink is None:
            log.debug("admission %s", row)
            return
        try:
            self._sink(row)
        except Exception:  # noqa: BLE001 — a record never stops admission
            log.exception("admission record failed")


def _minutes(s: float) -> str:
    if s < 90:
        return f"{s:.0f} s"
    if s < 5400:
        return f"{s / 60:.0f} min"
    return f"{s / 3600:.1f} h"


__all__ = ["ALERT_AFTER_S", "AdmissionPolicy", "BACKOFF_S", "NIGHT_END", "NIGHT_START",
           "PRIORITY_HEADER", "QUIET", "SCHEDULED", "SKIP", "SKIPPED_HEADER", "job_priority", "priority_headers", "USER_PROGRAMS", "WAIT", "blocked_text",
           "in_window", "policy_config", "request_priority"]
