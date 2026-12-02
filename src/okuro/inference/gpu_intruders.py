# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: User-program LOG — every VRAM holder gpu_truth classes as a user
#          program (software outside okuro) is recorded (first seen, last
#          seen, identity, GPU, VRAM) to a rotating JSONL log under OKURO_HOME:
#          the history source of the GPU page. Nothing is announced here (a
#          user program is named only when it blocks a job — gpu_policy) and
#          nothing is ever freed, stopped or killed: there is no reclaim mode.
# index:
#   config          def observe_config (gpu.observe.*)
#   notify          def build_notifier (owner notices → okuro.notify.owner items; channels
#                   for agents; ntfy only for test/agent posts) · OWNER_TTL_S
#   class IntruderWatch   (tick / active / dump / load; JSONL with rotation)
# AGENT_HEADER_END -->
"""User-program log (was: intruder observe mode).

Config (``conventions.gpu.observe``)::

    gpu:
      observe:
        interval_s: 5            # GPU-owner pass cadence
        notify:                  # where okuro's GPU alerts go (gpu_policy, overcommit, config)
          channels: [bootstrap]  # okuro's notification channels (sense.channels)
          http: {url: http://127.0.0.1:12586, topic: okuro-gpu}   # test/agent posts only

P5 (owner decision 2026-10-03): okuro never pushes other software off a GPU.
The former ``mode: reclaim`` option is gone — a config that still sets it is
ignored with a warning — and so are ``grace_s`` and the "X holds VRAM"
announcements (``notify_min_gb``): a user program is mentioned only when it
blocks a job, with the job and the GB it needs (gpu_policy).

A user program is keyed by IDENTITY (container / unit / executable + command
line), not by pid: a restarted program is the same program. It counts as gone
when it was not seen for ``gone_after_s``. Events in the log (unchanged
format; ``class`` added): ``seen`` and ``gone`` (with first/last seen and
peak VRAM), and (P5) ``blocking`` with ``blocked: true`` and the ``job`` when a
user program blocked a lease request. ``mode`` stays ``observe`` for readers of older lines.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

log = logging.getLogger("okuro.inference.gpu_intruders")

OBSERVE = "observe"
INTERVAL_S = 5.0
GONE_AFTER_S = 15.0
LOG_MAX_BYTES = 5 * 1024 * 1024
LOG_KEEP = 3


def _conv(key: str, default=None, conv: Optional[dict] = None):
    from okuro.inference.gpu_governor import _conv as conv_get

    return conv_get(key, default, conv)


def observe_config(conv: Optional[dict] = None) -> dict:
    raw = _conv("gpu.observe", None, conv) or {}
    raw = raw if isinstance(raw, dict) else {}
    if str(raw.get("mode") or OBSERVE).strip().lower() != OBSERVE:
        log.warning("gpu.observe.mode=%s is ignored: okuro never pushes other software off a "
                    "GPU (the reclaim mode was removed in P5)", raw.get("mode"))
    return {"interval_s": max(1.0, float(raw.get("interval_s", INTERVAL_S))),
            "mode": OBSERVE,
            "notify": raw.get("notify") if isinstance(raw.get("notify"), dict) else {}}


def default_log_path() -> Path:
    from okuro.db.engine import okuro_home

    return okuro_home() / "logs" / "gpu-intruders.jsonl"


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


# ---- notify -----------------------------------------------------------------------

#: How long a GPU owner-notice item lives without a re-fire (okuro.notify.owner
#: TTL), by the notifier's ``context["kind"]``: an over-booking is re-alerted
#: every 15 min while it lasts (gpu_service), a blocked job on its backoff
#: (last step 4 h). A config error closes when the GPU owner starts clean
#: (gpu_service.enable_runtimes), not by time.
OWNER_TTL_S = {"gpu_overcommit": 3600.0, "gpu_admission": 6 * 3600.0}


def build_notifier(notify: Optional[dict] = None, *, transports=None, sent_log=None,
                   owner_db=None) -> Callable[[object, dict], list]:
    """``notify(notice, context)`` → delivery rows.

    An OWNER notice becomes its okuro.notify.owner item (one per problem,
    linked to the GPU page, pushed by okuro's own web push when it needs him)
    and still reaches the configured ``channels`` (default ``[bootstrap]``:
    the next agent's bootstrap) — never ntfy any more (owner ruling
    2026-11-03). Agent and test notices go to ``channels`` and, when
    ``http.url`` is set, to ntfy (okuro.notify routes them to the test topic).
    okuro.notify owns the wording, the audience guard and the dedupe."""
    notify = notify or {}
    channels = notify.get("channels", ["bootstrap"])
    channels = [str(c) for c in channels] if isinstance(channels, list) else []
    http = notify.get("http") if isinstance(notify.get("http"), dict) else {}
    url = ""
    if http.get("url"):
        url = str(http["url"]).rstrip("/")
        if http.get("topic"):
            url = f"{url}/{http['topic']}"

    def send(notice, context: dict) -> list:
        from okuro.notify.deliver import send as deliver
        from okuro.notify.notice import OWNER

        if notice.audience == OWNER and not notice.test:
            from okuro.notify.owner import notify_owner

            rows = notify_owner(notice, ttl_s=OWNER_TTL_S.get(str((context or {}).get("kind"))),
                                transports=transports, db=owner_db)["rows"]
            # the queue owns the owner's phone: no ntfy, no second push
            targets = [c for c in channels if c not in ("ntfy", "push")]
            return rows + (deliver(notice, targets, transports=transports, sent_log=sent_log)
                           if targets else [])
        targets = list(channels) + (["ntfy"] if url else [])
        return deliver(notice, targets, ntfy_url=url, transports=transports, sent_log=sent_log)

    return send


# ---- watch ------------------------------------------------------------------------

class IntruderWatch:
    """The user-program log (name kept: the log file and its readers)."""

    def __init__(self, *, log_path: Optional[Path] = None,
                 gone_after_s: float = GONE_AFTER_S, clock: Optional[Callable[[], float]] = None,
                 max_bytes: int = LOG_MAX_BYTES, keep: int = LOG_KEEP):
        self.log_path = Path(log_path) if log_path is not None else default_log_path()
        self.mode = OBSERVE
        self.gone_after_s = float(gone_after_s)
        self._clock = clock or time.time
        self.max_bytes = int(max_bytes)
        self.keep = int(keep)
        self._active: dict[str, dict] = {}

    # ---- persistence (the GPU owner keeps the active set across restarts) ----
    def dump(self) -> list[dict]:
        return [dict(v) for v in self._active.values()]

    def load(self, rows: Optional[list[dict]]) -> None:
        for r in rows or []:
            if isinstance(r, dict) and r.get("key"):
                self._active[str(r["key"])] = dict(r)

    def active(self) -> list[dict]:
        return sorted(self.dump(), key=lambda r: r.get("first_seen", 0))

    # ---- log ----
    def _rotate(self) -> None:
        try:
            if self.log_path.stat().st_size < self.max_bytes:
                return
        except OSError:
            return
        for n in range(self.keep - 1, 0, -1):
            src = self.log_path.with_name(f"{self.log_path.name}.{n}")
            if src.exists():
                src.replace(self.log_path.with_name(f"{self.log_path.name}.{n + 1}"))
        self.log_path.replace(self.log_path.with_name(f"{self.log_path.name}.1"))

    def _write(self, event: dict) -> None:
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            self._rotate()
            with self.log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(event, default=str) + "\n")
        except OSError:
            log.exception("user-program log write failed")

    # ---- pass ----
    def tick(self, classified: dict[int, list[dict]]) -> list[dict]:
        """Record this pass's user programs; returns the events written."""
        from okuro.inference.gpu_truth import LEGACY_CLASSES, USER_PROGRAM

        now = self._clock()
        seen: dict[str, dict] = {}
        for gpu, rows in classified.items():
            for r in rows:
                if LEGACY_CLASSES.get(r.get("class"), r.get("class")) != USER_PROGRAM:
                    continue
                cur = seen.setdefault(r["key"], {
                    "key": r["key"], "identity": r.get("identity"), "pids": [],
                    "container": r.get("container"), "unit": r.get("unit"),
                    "name": r.get("name"), "cmdline": (r.get("cmdline") or "")[:200],
                    "vram_mb": {}})
                if r.get("pid") not in cur["pids"]:
                    cur["pids"].append(r.get("pid"))
                g = str(int(gpu))
                cur["vram_mb"][g] = cur["vram_mb"].get(g, 0) + int(r.get("used_mb") or 0)
        events: list[dict] = []
        for key, cur in seen.items():
            st = self._active.get(key)
            if st is None:
                st = dict(cur, first_seen=now, last_seen=now, peak_mb=dict(cur["vram_mb"]))
                self._active[key] = st
                events.append(self._event("seen", st, now))
                continue
            st.update(last_seen=now, pids=cur["pids"], vram_mb=cur["vram_mb"])
            for g, mb in cur["vram_mb"].items():
                st["peak_mb"][g] = max(int(st["peak_mb"].get(g, 0)), int(mb))
        for key in list(self._active):
            if key in seen:
                continue
            st = self._active[key]
            if now - float(st.get("last_seen", now)) < self.gone_after_s:
                continue
            self._active.pop(key)
            events.append(self._event("gone", st, now))
        for ev in events:
            self._write(ev)
        return events

    def blocking(self, job: str, gpu: Optional[int], holders: list[dict], *, event: str) -> list[dict]:
        """P5: the user programs that blocked ``job`` on ``gpu`` (an admission
        decision ``blocked``/``skipped``) — one ``blocking`` line each, with
        ``blocked: true``, so the GPU page history shows "user program
        blocking" however long ago the program was first seen."""
        from okuro.inference.gpu_truth import USER_PROGRAM

        now = self._clock()
        out = []
        for h in holders or []:
            if h.get("kind") != USER_PROGRAM:
                continue
            ev = {"event": "blocking", "at": _iso(now), "blocked": True, "class": USER_PROGRAM,
                  "identity": h.get("who"), "name": h.get("who"), "pids": h.get("pids"),
                  "vram_mb": {str(gpu if gpu is not None else 0): int(float(h.get("gb") or 0) * 1024)},
                  "job": job, "decision": event, "mode": self.mode}
            self._write(ev)
            out.append(ev)
        return out

    def _event(self, kind: str, st: dict, now: float) -> dict:
        from okuro.inference.gpu_truth import USER_PROGRAM

        return {"event": kind, "at": _iso(now), "key": st["key"], "identity": st.get("identity"),
                "pids": st.get("pids"), "container": st.get("container"), "unit": st.get("unit"),
                "name": st.get("name"), "cmdline": st.get("cmdline"),
                "vram_mb": st.get("vram_mb"), "peak_mb": st.get("peak_mb"),
                "first_seen": _iso(float(st["first_seen"])),
                "last_seen": _iso(float(st["last_seen"])), "mode": self.mode,
                "class": USER_PROGRAM}


#: The name P5 gives it; ``IntruderWatch`` stays for importers.
UserProgramLog = IntruderWatch

__all__ = ["INTERVAL_S", "IntruderWatch", "OBSERVE", "OWNER_TTL_S", "UserProgramLog", "build_notifier",
           "default_log_path", "observe_config"]
