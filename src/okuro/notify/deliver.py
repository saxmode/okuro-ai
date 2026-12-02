# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The ONE send path for system messages: audience guard (agent text
#          never reaches desktop, ntfy or the owner's devices) → dedupe + rate
#          limit by dedupe_key → render per channel → transport (okuro.net.ntfy,
#          the desktop and bootstrap channels, okuro's own web push). Every
#          outcome comes back as a result row.
# index:
#   CHANNELS / PUSH_CHANNELS / MAX_PER_HOUR
#   class Transports      (injectable: tests use fakes, never the phone)
#   class SentLog         (dedupe state, file-locked JSON under OKURO_HOME)
#   def test_topic        (agent/test posts: ntfy topic the phone does not follow)
#   quiet hours           quiet_window / is_quiet (= GPU night rule) · HeldQueue · digest · flush_held
#   def send              (test routing → quiet hours → dedupe → render → transport)
#   SETTLED / def settled (did the send reach a final answer — the one predicate callers use)
# AGENT_HEADER_END -->
"""Delivery for :class:`~okuro.notify.notice.Notice`.

Channels: ``ntfy`` (needs a URL: ``<server>/<topic>``), ``desktop``
(notify-send / osascript), ``push`` (okuro's own notifications on the devices
where the owner turned them on — okuro.notify.push), ``bootstrap`` (the next
agent's packet), ``cli`` (returned as text — the caller prints it).

ONE voice (owner ruling 2026-11-12): only okuro talks to the owner, through
its own push. An owner notice asked for ``ntfy`` or ``desktop`` is delivered
by ``push`` instead (row status ``rerouted``) — every caller, old or new.
Push words come from :mod:`okuro.notify.humanize` (a normal sentence).

Audience guard: an ``agent`` notice is refused on ``desktop`` and ``push``,
and its ntfy goes to the test topic — the class behind the critical "Okuro"
pop-ups that were reminders agents wrote for agents (audit 02539645,
offender #1).

Dedupe: the same ``dedupe_key`` is sent again only when its headline changed,
its severity went up, or ``repeat_after_s`` passed — and never more than
:data:`MAX_PER_HOUR` times an hour. Suppressed sends are result rows with
``status: "suppressed"``, so callers can log them.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Optional

from . import render
from .humanize import humanize
from .notice import AGENT, INFO, NOTHING_TO_DO, SEVERITIES, Notice

log = logging.getLogger("okuro.notify")

CHANNELS = ("ntfy", "desktop", "push", "bootstrap", "cli")
PUSH_CHANNELS = ("ntfy", "desktop", "push")
MAX_PER_HOUR = 4
_KEEP_S = 7 * 24 * 3600.0

#: Result statuses that are a FINAL answer: delivered, or held / suppressed /
#: refused by a rule of :func:`send`. Sending the same notice again gets the
#: same answer, so a caller that retries until "delivered" must stop here.
#: ``failed`` and ``skipped`` (no ntfy URL) are not final — a transport or the
#: config can recover. A refusal is the policy working, never a failed push.
SETTLED = frozenset({"sent", "held", "suppressed", "refused"})


def settled(rows: Iterable[dict]) -> bool:
    """Did any channel reach a final answer for this send (see :data:`SETTLED`)?

    The ONE predicate for "stop retrying this notice". Callers that kept their
    own list missed a status the moment :func:`send` gained a rule — rule 2
    (refused) left health "Fixed" notices re-sent every poll, forever.
    """
    return any(r.get("status") in SETTLED for r in rows)


def _ntfy_post(url: str, msg: dict) -> int:
    from okuro.net.ntfy import publish

    return publish(url, msg["body"], msg["title"], priority=msg["priority"], tags=msg["tags"])


def _desktop_post(msg: dict, n: Notice) -> dict:
    from okuro.sense.channels.base import Message
    from okuro.sense.channels.desktop import DesktopChannel

    ch = DesktopChannel()
    r = ch.send(Message(title=msg["summary"], body=msg["body"],
                        urgency=render.CHANNEL_URGENCY[n.severity], source=n.source,
                        context={"dedupe_key": n.dedupe_key}))
    return {"status": str(r.status.value), "error": r.error}


def _push_post(payload: dict, n: Notice) -> dict:
    from .push import send_all

    return send_all(payload, urgency=render.PUSH_URGENCY[n.severity])


def _bootstrap_post(entry: dict, n: Notice) -> dict:
    from okuro.sense.channels.base import Message
    from okuro.sense.channels.bootstrap import BootstrapChannel

    r = BootstrapChannel().send(Message(title=entry["title"], body=entry["body"],
                                        urgency=render.CHANNEL_URGENCY[n.severity],
                                        source=n.source, context={"notice": entry["notice"]}))
    return {"status": str(r.status.value), "error": r.error}


@dataclass
class Transports:
    """Where rendered messages go. Tests pass fakes; the defaults are the
    real ntfy server, notify-send, okuro's web push and the bootstrap queue."""

    ntfy: Callable[[str, dict], int] = _ntfy_post
    desktop: Callable[[dict, Notice], dict] = _desktop_post
    bootstrap: Callable[[dict, Notice], dict] = _bootstrap_post
    #: ``(payload, notice) -> {status, error?, devices, sent_to}`` (okuro.notify.push.send_all)
    push: Callable[[dict, Notice], dict] = _push_post


def default_state_path() -> Path:
    from okuro.db.engine import okuro_home

    return okuro_home() / "notify" / "sent.json"


class SentLog:
    """``{dedupe_key: {headline, severity, last, times: [ts…]}}`` in one JSON
    file, read-modify-written under an flock so the GPU owner, the reminder
    timer and ``okuro notify`` can share it."""

    def __init__(self, path: Optional[Path] = None):
        self.path = Path(path) if path is not None else default_state_path()

    @contextlib.contextmanager
    def _locked(self):
        from okuro.system import file_lock

        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path.with_suffix(".lock"), "a+") as lk:
            file_lock.lock(lk)
            try:
                try:
                    data = json.loads(self.path.read_text() or "{}")
                except (OSError, ValueError):
                    data = {}
                yield data
                tmp = self.path.with_suffix(f".tmp{os.getpid()}")
                tmp.write_text(json.dumps(data))
                tmp.replace(self.path)
            finally:
                file_lock.unlock(lk)

    def claim(self, n: Notice, now: float) -> Optional[str]:
        """None = send it (and it is recorded); else why it is suppressed."""
        with self._locked() as data:
            for k in [k for k, v in data.items() if now - float(v.get("last", 0)) > _KEEP_S]:
                data.pop(k, None)
            prev = data.get(n.dedupe_key)
            times = [t for t in (prev or {}).get("times", []) if now - t < 3600.0]
            if prev:
                same = prev.get("headline") == n.headline
                louder = (SEVERITIES.index(n.severity)
                          > SEVERITIES.index(prev.get("severity", n.severity)))
                if same and not louder and now - float(prev.get("last", 0)) < n.repeat_after_s:
                    return f"sent {now - float(prev['last']):.0f} s ago"
                if len(times) >= MAX_PER_HOUR and not louder:
                    return f"{MAX_PER_HOUR} sends in the last hour for this key"
            data[n.dedupe_key] = {"headline": n.headline, "severity": n.severity, "last": now,
                                  "times": times + [now]}
        return None


TEST_TOPIC = "okuro-test"


def test_topic(conv: Optional[dict] = None) -> str:
    """The ntfy topic for agent and test posts (``notify.test_topic``) — one
    the owner's phone does not subscribe to."""
    try:
        from okuro.inference.gpu_governor import _conv

        return str(_conv("notify.test_topic", TEST_TOPIC, conv) or TEST_TOPIC)
    except Exception:  # noqa: BLE001
        return TEST_TOPIC


def _to_test_topic(url: str) -> str:
    """``<server>/<owner topic>`` → ``<server>/<test topic>``."""
    base = url.rstrip("/").rsplit("/", 1)[0] if "/" in url.split("://", 1)[-1] else url
    return f"{base}/{test_topic()}"


def owner_ntfy_url(conv: Optional[dict] = None) -> str:
    """okuro's owner ntfy topic: ``notify.owner_topic`` in conventions, default
    ``okuro-gpu`` — the one okuro topic the ntfy ACL and the phone already
    carry. Server: ``notify.ntfy_url`` / $OKURO_NTFY_URL / the local server."""
    from okuro.cli.cmd_notify import DEFAULT_SERVER
    from okuro.inference.gpu_governor import _conv

    server = str(_conv("notify.ntfy_url", "", conv) or os.environ.get("OKURO_NTFY_URL")
                 or DEFAULT_SERVER)
    topic = str(_conv("notify.owner_topic", "okuro-gpu", conv) or "okuro-gpu")
    return f"{server.rstrip('/')}/{topic}"


#: Channels that once reached the owner beside okuro itself. Retired for the
#: owner 2026-11-12: his phone hears only okuro's own push.
RETIRED_FOR_OWNER = ("ntfy", "desktop")


def owner_channels(n: Notice, wanted: list[str]) -> tuple[list[str], list[dict]]:
    """``(channels, rows)``: an owner notice that asks for a retired channel
    gets ``push`` instead, once. Agent and test notices keep their routes (the
    audience guard sends them to the test topic or the next agent)."""
    if n.audience == AGENT or n.test:
        return wanted, []
    hit = [c for c in wanted if c in RETIRED_FOR_OWNER]
    if not hit:
        return wanted, []
    rows = [{"channel": c, "status": "rerouted",
             "error": "only okuro talks to the owner — sent as okuro's own push"} for c in hit]
    keep = [c for c in wanted if c not in RETIRED_FOR_OWNER]
    if "push" not in keep:
        keep.append("push")
    return keep, rows


def _under_test() -> bool:
    return bool(os.environ.get("PYTEST_CURRENT_TEST"))


# ---- quiet hours ------------------------------------------------------------------

def quiet_window(conv: Optional[dict] = None) -> tuple:
    """``((h, m), (h, m), tz)`` of the night — the SAME window as the GPU
    night rule (``gpu.policy.night``, default 01:30–09:00), or None when the
    night rule is off. One source of truth for "the owner is asleep"."""
    from okuro.inference.gpu_policy import policy_config

    cfg = policy_config(conv)
    return None if not cfg["night"] else (cfg["night"][0], cfg["night"][1], cfg["tz"])


def is_quiet(now: Optional[float] = None, *, window=None) -> bool:
    from datetime import datetime

    from okuro.inference.gpu_policy import in_window

    if window is None and os.environ.get("OKURO_NOTIFY_QUIET", "").lower() == "off":
        return False
    w = quiet_window() if window is None else window
    if not w:
        return False
    ts = time.time() if now is None else now
    t = None
    if w[2]:
        try:
            from zoneinfo import ZoneInfo

            t = datetime.fromtimestamp(ts, ZoneInfo(w[2]))
        except Exception:  # noqa: BLE001 — unknown zone: local time
            t = None
    t = t or datetime.fromtimestamp(ts).astimezone()
    return in_window((t.hour, t.minute), w[0], w[1])


def default_held_path() -> Path:
    from okuro.db.engine import okuro_home

    return okuro_home() / "notify" / "held.json"


class HeldQueue:
    """Owner notices held during quiet hours: ``[{notice, channel, url, at}]``."""

    def __init__(self, path: Optional[Path] = None):
        self.path = Path(path) if path is not None else default_held_path()

    @contextlib.contextmanager
    def _locked(self):
        from okuro.system import file_lock

        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path.with_suffix(".lock"), "a+") as lk:
            file_lock.lock(lk)
            try:
                try:
                    data = json.loads(self.path.read_text() or "[]")
                except (OSError, ValueError):
                    data = []
                box = {"rows": data if isinstance(data, list) else []}
                yield box
                tmp = self.path.with_suffix(f".tmp{os.getpid()}")
                tmp.write_text(json.dumps(box["rows"]))
                tmp.replace(self.path)
            finally:
                file_lock.unlock(lk)

    def hold(self, n: Notice, channel: str, url: str, now: float) -> None:
        with self._locked() as box:
            box["rows"].append({"notice": n.to_dict(), "channel": channel, "url": url, "at": now})

    def take(self, channel: Optional[str] = None) -> list[dict]:
        """Empty the queue (``channel``: only that channel's rows) and return them."""
        with self._locked() as box:
            if channel is None:
                rows, box["rows"] = box["rows"], []
            else:
                rows = [r for r in box["rows"] if r.get("channel") == channel]
                box["rows"] = [r for r in box["rows"] if r.get("channel") != channel]
        return rows


def digest(rows: list[dict]) -> Notice:
    """One morning notice for the notices held overnight (fixed template)."""
    notices = []
    for r in rows:
        try:
            notices.append(Notice.from_dict(r["notice"]))
        except (TypeError, ValueError, KeyError):
            continue
    count = len(notices)
    worst = max((SEVERITIES.index(x.severity) for x in notices), default=0)
    act = [x for x in notices if x.action != "Nothing to do."]
    lines = [f"• {x.headline}" + ("" if x.action == "Nothing to do." else f" → {x.action}")
             for x in notices]
    return Notice(headline=f"Overnight: {count} message{'s' if count != 1 else ''} held for the morning",
                  action=(f"{len(act)} of them need{'s' if len(act) == 1 else ''} you — open "
                          f"okuro's Inbox." if act else "Nothing to do."),
                  severity=SEVERITIES[min(worst, SEVERITIES.index("warning"))],
                  source="okuro-notify", dedupe_key="notify:morning-digest", link="/start/inbox",
                  repeat_after_s=0.0, details="\n".join(lines)[:3000])


def _held_for_test(row: dict) -> bool:
    n = row.get("notice") or {}
    return bool(n.get("test")) or n.get("audience") == AGENT


def flush_held(*, now: Optional[float] = None, transports: Optional[Transports] = None,
               held: Optional[HeldQueue] = None, window=None) -> list[dict]:
    """Outside quiet hours: send ONE digest per held target (channel + topic)
    and empty the queue. Called by the reminder timer (every minute), by any
    send outside the night, and by ``okuro notify --flush-held``."""
    ts = time.time() if now is None else now
    if is_quiet(ts, window=window):
        return []
    q = held or HeldQueue()
    if not q.path.exists():
        return []
    rows = q.take()
    if not rows:
        return []
    tr = transports or Transports()
    by: dict[tuple, list] = {}
    for r in rows:
        channel, url = r.get("channel"), r.get("url") or ""
        if channel in RETIRED_FOR_OWNER and not _held_for_test(r):
            channel, url = "push", ""
        by.setdefault((channel, url), []).append(r)
    out = []
    for (channel, url), group in by.items():
        d = digest(group)
        try:
            if channel == "ntfy":
                code = tr.ntfy(url, render.ntfy(d))
                out.append({"channel": channel, "status": "sent" if 200 <= int(code) < 300 else
                            "failed", "http": int(code), "digest_of": len(group)})
            elif channel == "desktop":
                out.append(dict(tr.desktop(render.desktop(d), d), channel=channel,
                                digest_of=len(group)))
            elif channel == "push":
                out.append(dict(tr.push(render.push(d, humanize(d)), d), channel=channel,
                                digest_of=len(group)))
        except Exception as exc:  # noqa: BLE001
            log.exception("notify: morning digest on %s failed", channel)
            out.append({"channel": channel, "status": "failed", "error": str(exc)})
    return out


def send(n: Notice, channels: Iterable[str], *, ntfy_url: str = "",
         transports: Optional[Transports] = None, sent_log: Optional[SentLog] = None,
         now: Optional[float] = None, dedupe: bool = True, quiet: Optional[bool] = None,
         held: Optional[HeldQueue] = None) -> list[dict]:
    """Send ``n`` to ``channels``. Returns one row per channel:
    ``{channel, status, error?, text?}`` — status ``sent`` / ``failed`` /
    ``refused`` (audience guard) / ``suppressed`` (dedupe) / ``held`` (quiet
    hours) / ``skipped`` / ``unavailable`` (push cannot run here).

    Rules, in order:
    1. agent or test notice → never the desktop, never the owner's devices
       (push); ntfy goes to the TEST topic. Under pytest every ntfy post with
       the real transports goes there too, and push with the real transports
       is refused (web push has no test topic).
    2. an INFO notice whose action is "Nothing to do" never PUSHES (desktop,
       ntfy): an interruption with nothing to act on is noise. It still
       reaches ``bootstrap``/``cli`` when asked for. Both conditions: the
       Notice default action is "Nothing to do.", so the action alone would
       silence every notice that never set one; severity alone would silence
       the owner's own low-urgency reminders.
    3. owner notice, not urgent, during quiet hours (the GPU night window) →
       held for ONE morning digest (``flush_held``). Urgent always pushes.
    4. dedupe + rate limit by ``dedupe_key``."""
    tr = transports or Transports()
    ts = time.time() if now is None else now
    wanted = [c for c in dict.fromkeys(str(c) for c in channels)]
    out: list[dict] = []
    for c in wanted:
        if c not in CHANNELS:
            out.append({"channel": c, "status": "failed", "error": f"unknown channel {c!r}"})
    wanted = [c for c in wanted if c in CHANNELS]
    to_test = n.audience == AGENT or n.test
    wanted, rerouted = owner_channels(n, wanted)
    out += rerouted
    if to_test and "desktop" in wanted:
        out.append({"channel": "desktop", "status": "refused",
                    "error": "agent and test notices never reach the owner's desktop"})
        wanted = [c for c in wanted if c != "desktop"]
    if "push" in wanted and (to_test or (transports is None and _under_test())):
        out.append({"channel": "push", "status": "refused",
                    "error": "agent and test notices never reach the owner's devices"})
        wanted = [c for c in wanted if c != "push"]
    if n.severity == INFO and n.action.startswith(NOTHING_TO_DO.rstrip(".")):
        for c in [c for c in wanted if c in PUSH_CHANNELS]:
            out.append({"channel": c, "status": "refused",
                        "error": "nothing to do — not worth an interruption"})
        wanted = [c for c in wanted if c not in PUSH_CHANNELS]
    if ntfy_url and (to_test or (transports is None and _under_test())):
        # a test run with the real transports never posts to an owner topic
        ntfy_url = _to_test_topic(ntfy_url)
        to_test = True
    push = [c for c in wanted if c in PUSH_CHANNELS]
    if push and not to_test and n.severity != "urgent":
        if quiet is None:
            try:
                quiet = is_quiet(ts)
            except Exception:  # noqa: BLE001 — no window config: never hold
                quiet = False
        if quiet:
            q = held or HeldQueue()
            for c in push:
                if c == "ntfy" and not ntfy_url:
                    continue
                q.hold(n, c, ntfy_url if c == "ntfy" else "", ts)
                out.append({"channel": c, "status": "held",
                            "error": "quiet hours — in the morning digest"})
            wanted = [c for c in wanted if c not in PUSH_CHANNELS]
            push = []
    if push and dedupe:
        why = (sent_log or SentLog()).claim(n, ts)
        if why:
            out.extend({"channel": c, "status": "suppressed", "error": why} for c in push)
            wanted = [c for c in wanted if c not in PUSH_CHANNELS]
    for c in wanted:
        try:
            if c == "ntfy":
                if not ntfy_url:
                    out.append({"channel": c, "status": "skipped", "error": "no ntfy URL configured"})
                    continue
                code = tr.ntfy(ntfy_url, render.ntfy(n))
                row = {"channel": c, "status": "sent" if 200 <= int(code) < 300 else "failed",
                       "http": int(code)}
                if to_test:
                    row["topic"] = test_topic()
                out.append(row)
            elif c == "desktop":
                out.append(dict(tr.desktop(render.desktop(n), n), channel=c))
            elif c == "push":
                out.append(dict(tr.push(render.push(n, humanize(n)), n), channel=c))
            elif c == "bootstrap":
                out.append(dict(tr.bootstrap(render.bootstrap(n), n), channel=c))
            elif c == "cli":
                out.append({"channel": c, "status": "sent", "text": render.cli(n)})
        except Exception as exc:  # noqa: BLE001 — one channel failing never stops the others
            log.exception("notify: %s failed", c)
            out.append({"channel": c, "status": "failed", "error": str(exc)})
    return out


__all__ = ["CHANNELS", "HeldQueue", "MAX_PER_HOUR", "PUSH_CHANNELS", "SETTLED", "SentLog", "TEST_TOPIC",
           "RETIRED_FOR_OWNER", "Transports", "default_state_path", "digest", "flush_held", "is_quiet",
           "owner_channels", "owner_ntfy_url", "quiet_window", "send", "settled", "test_topic"]
