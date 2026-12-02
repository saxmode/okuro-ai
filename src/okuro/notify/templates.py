# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Every okuro system message as a fixed template → Notice. GPU
#          admission (waiting · skipped · started · stopped waiting), GPU
#          over-reserved, runtime config, Docker GPU gate, reminders, AI quota.
#          The GPU wait cause is decided here from the numbers, so a shortfall
#          made by okuro's own safety margin or reservations never tells the
#          owner to close a program. Every owner action names an okuro place
#          (and links it), never a command.
# index:
#   GPU_PAGE / BRIDGE_PAGE / HEALTH_PANEL / SERVICES_PAGE / KEYRING_PAGE /
#   INBOX_REMINDERS / INBOX_SIGNALS    (the okuro places a notice links to)
#   def gpu_cause            (explain → user_programs | margin | okuro | queue | loading)
#   def gpu_reason           (one plain line: what the job needs and why it waits)
#   def gpu_waiting / gpu_held / gpu_skipped / gpu_started / gpu_gave_up
#   def gpu_over_reserved / gpu_config_bad / docker_gate
#   def reminder / quota_used / quota_pace / lessons_pending
# AGENT_HEADER_END -->
"""Fixed templates. Each returns a :class:`Notice`; nothing here calls a
model. Wording rules: lead with the answer, plain words (see ``vocab``), say
what to do or "Nothing to do.", details last.

WHERE TO ACT IS AN OKURO PLACE (owner ruling 2026-11-01: a phone notice he
cannot act on does not work). An action names the page or button; the
notice's ``link`` opens it from the phone. A command is never owner text
(okuro.notify.notice refuses one in an action)."""

from __future__ import annotations

import re
from typing import Optional

from .notice import AGENT, INFO, NORMAL, NOTHING_TO_DO, OWNER, WARNING, Notice, headline_problems
from .vocab import clock, gb, gpu_name, minutes, plain, program_name, scrub

#: The okuro places an owner notice links to (paths inside okuro, Notice.link).
GPU_PAGE = "/system/gpu"
BRIDGE_PAGE = "/work/bridge"
#: SYSTEM · Health with the bottom-right health bell's panel open (?health=open).
HEALTH_PANEL = "/system/health?health=open"
SERVICES_PAGE = "/system/services"
KEYRING_PAGE = "/system/settings?tab=keyring"
INBOX_REMINDERS = "/start/inbox?kind=reminder"
INBOX_SIGNALS = "/start/inbox?kind=signal"

_EPS = 1e-9

USER_PROGRAMS, MARGIN, OKURO, QUEUE, LOADING = "user_programs", "margin", "okuro", "queue", "loading"


def _job(job: str) -> str:
    """A job name fit for a headline, read as a person reads it: okuro's one
    model-name humanizer ("text.gemma-4-12b-it-heretic-gguf.q4-k-m" -> "Gemma 4
    (12B)"; owner 2026-11-04 — raw ids are hard to read). A ``runtime:`` /
    ``standing:`` holder is named without its prefix."""
    from okuro.ai_models.model_names import humanize

    j = str(job or "").strip()
    head, sep, rest = j.partition(":")
    if sep and head in ("runtime", "standing") and rest:
        j = rest.removesuffix(".service")
    # an id-like name is humanized; a phrase someone wrote ("qwen on img") is
    # already words and stays as written
    j = humanize(j) if j and " " not in j else j
    return j if j and not headline_problems(j) and len(j) <= 40 else "A GPU job"


def _f(d: dict, key: str) -> Optional[float]:
    v = (d or {}).get(key)
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def _programs(explain: dict) -> list[dict]:
    """Programs the owner could close: user programs doing compute work. The
    desktop and graphics-only holders are never on this list."""
    return [h for h in (explain or {}).get("holders") or []
            if h.get("kind") == "user_program" and h.get("compute", True)]


def gpu_cause(explain: dict) -> str:
    """Why a GPU request waits, from the numbers — not from who is present.

    ``margin``: the memory is physically free; only okuro's own safety margin
    is short (the measured 0.3 GB / 2 GB case). ``okuro``: okuro's own
    reservations hold the room. ``user_programs``: programs outside okuro
    hold memory the job needs. ``queue`` / ``loading`` end on their own."""
    ex = explain or {}
    if ex.get("cause"):
        return str(ex["cause"])
    kind = ex.get("blocked_by")
    if kind in (QUEUE, LOADING):
        return kind
    if kind != USER_PROGRAMS:
        return OKURO
    need, free = _f(ex, "need_gb"), _f(ex, "free_gb")
    if not ex.get("whole_gpu") and need is not None and free is not None and free >= need - _EPS:
        return MARGIN
    return USER_PROGRAMS


def _shortfall(explain: dict) -> Optional[float]:
    need, free, margin = _f(explain, "need_gb"), _f(explain, "free_gb"), _f(explain, "margin_gb")
    if need is None or free is None:
        return None
    return max(0.0, need - (free - (margin if margin is not None else 2.0)))


def gpu_reason(explain: dict) -> str:
    """One plain line for logs, `okuro gpu status` and notice details."""
    ex = explain or {}
    job, g = str(ex.get("job") or "the job"), gpu_name(ex.get("gpu"))
    cause = gpu_cause(ex)
    if cause == QUEUE:
        return f"{job} is in the waiting line for {g}"
    if cause == LOADING:
        return f"{job} waits while another model loads on {g} (one load at a time)"
    need, free, margin = _f(ex, "need_gb"), _f(ex, "free_gb"), _f(ex, "margin_gb")
    if ex.get("whole_gpu"):
        head = f"{job} needs all of {g} (its memory use is not measured yet)"
    elif need is not None:
        head = f"{job} needs {gb(need)} on {g}"
        if free is not None:
            head += f"; {gb(free)} is free"
            if margin:
                head += f", {gb(max(0.0, free - margin))} usable after the {gb(margin)} safety margin"
    else:
        head = f"{job} waits for {g}"
    progs = _programs(ex)
    if cause == MARGIN:
        tail = "short only because of okuro's safety margin"
    elif cause == USER_PROGRAMS and progs:
        tail = ", ".join(f"{program_name(h['who'])} uses {gb(h['gb'])}" for h in progs[:3])
    else:
        tail = _okuro_tail(ex, need, margin)
    return f"{head}; {tail}"


def _okuro_tail(ex: dict, need: Optional[float], margin: Optional[float]) -> str:
    """Why okuro itself (not a program the owner could close) holds the room."""
    own = [h for h in ex.get("holders") or [] if h.get("kind") in ("lease", "okuro_tenant")]
    names = ", ".join(f"{program_name(h['who'])} uses {gb(h['gb'])}" for h in own[:3])
    if ex.get("whole_gpu"):
        if _f(ex, "okuro_gb") is not None:
            return (f"okuro's own work uses {gb(_f(ex, 'okuro_gb'))} on it "
                    f"(nothing idle to unload)")
        if _f(ex, "foreign_gb") is not None:
            return (f"{gb(_f(ex, 'foreign_gb'))} is used outside okuro (the GPU counts as free "
                    f"only below {gb(_f(ex, 'bar_gb'))})")
    ledger = _f(ex, "ledger_free_gb")
    if ledger is not None and need is not None and ledger - (margin or 0.0) >= need - _EPS:
        return "other software uses the memory (okuro's GPU page shows who)"
    return ("okuro's own GPU reservations hold the room"
            + (f" ({names})" if names else "") + "; nothing idle to unload")


def _wait_details(explain: dict, since: Optional[float], tz: Optional[str]) -> str:
    lines = [gpu_reason(explain)]
    if since is not None:
        lines.append(f"Waiting since {clock(since, tz)}.")
    lines.append("okuro never closes your programs.")
    return "\n".join(lines)


def gpu_waiting(job: str, explain: dict, *, since: Optional[float] = None, reminder: int = 0,
                tz: Optional[str] = None) -> Notice:
    """A job blocked on the GPU (day rule): what blocks it, what the owner can do."""
    j, g = _job(job), gpu_name((explain or {}).get("gpu"))
    again = f" (reminder {reminder})" if reminder else ""
    cause = gpu_cause(explain)
    short = _shortfall(explain)
    key = f"gpu:blocked:{job}"
    if cause == MARGIN:
        s = gb(short) if short else "a little"
        return Notice(headline=f"{j} is waiting for {s} more GPU memory on {g}{again}",
                      action=f"Nothing to do. It starts by itself when {s} more is free.",
                      severity=INFO, source="okuro-gpu", dedupe_key=key, link=GPU_PAGE,
                      details=_wait_details(explain, since, tz))
    progs = _programs(explain)
    if cause == USER_PROGRAMS and progs:
        names = [program_name(h["who"]) for h in progs[:2]]
        who = " and ".join(names)
        frees = gb(sum(float(h["gb"]) for h in progs[:2]))
        return Notice(headline=f"{j} is waiting: {who} is using {g}{again}",
                      action=f"Close {who} to let it start (frees {frees}), or let it wait.",
                      options=[f"Close {who}", "Let it wait — it starts by itself when the memory is free"],
                      severity=NORMAL, source="okuro-gpu", dedupe_key=key, link=GPU_PAGE,
                      details=_wait_details(explain, since, tz))
    return Notice(headline=f"{j} is waiting for okuro's other GPU work on {g}{again}",
                  action="Nothing to do. It starts when that work finishes.",
                  severity=INFO, source="okuro-gpu", dedupe_key=key, link=GPU_PAGE,
                  details=_wait_details(explain, since, tz))


def _raw_name(model: str) -> str:
    """The holder's own name as its unit / GPU page shows it, without the
    ledger's ``runtime:`` / ``standing:`` prefix."""
    m = str(model or "")
    head, sep, rest = m.partition(":")
    return (rest if sep and head in ("runtime", "standing") else m).removesuffix(".service")


def _held_why(h: dict) -> str:
    """Why a holder stays, in plain words; a runtime okuro does not manage is
    said as such (its reason names okuro's internal word)."""
    if h.get("kind") == "kept" and not h.get("okuro_may_stop"):
        return "okuro does not manage it, so okuro may not stop it"
    return plain(str(h.get("why") or "it still holds the memory"))


def gpu_held(job: str, explain: dict, *, since: Optional[float] = None, reminder: int = 0,
             tz: Optional[str] = None) -> Notice:
    """A job kept waiting (RECLAIM_WAIT_S or more) behind GPU holders okuro may
    not release itself (slotline step 4): a runtime a browser page keeps busy
    through its door WebSocket, a runtime okuro does not manage, a release
    that stalled. Names them; the stop on okuro's GPU page is offered only for
    okuro's own runtime (OD13: the owner's tap, never automatic)."""
    ex = explain or {}
    held = list(ex.get("held") or [])
    j, g = _job(job), gpu_name(ex.get("gpu") if ex.get("gpu") is not None
                               else (held[0].get("gpu") if held else None))
    again = f" (reminder {reminder})" if reminder else ""
    names = [_job(h.get("model", "")) for h in held[:2]] or ["another GPU job"]
    who = " and ".join(names)
    ours = [_job(h.get("model", "")) for h in held if h.get("okuro_may_stop")][:2]
    lines = [f"{_job(h.get('model', ''))} ({_raw_name(h.get('model', ''))}, "
             f"{gb(float(h.get('gb') or 0.0))} on {gpu_name(h.get('gpu'))}): "
             f"{_held_why(h)}." for h in held]
    if since is not None:
        lines.append(f"Waiting since {clock(since, tz)}.")
    lines.append("okuro never stops it by itself.")
    if ours:
        stop = " and ".join(ours)
        browser = any("websocket" in str(h.get("why") or "").lower() for h in held
                      if h.get("okuro_may_stop"))
        action = (f"Stop {stop} on okuro's GPU page to let it start"
                  + (", or close the browser tab that keeps it busy" if browser else "")
                  + ", or let it wait.")
        options = [f"Stop {stop} on okuro's GPU page",
                   "Let it wait — it starts once that memory is free"]
    else:
        action = (f"{who} is not okuro's to stop: end it where it was started, or let the "
                  f"job wait.")
        options = []
    return Notice(headline=f"{j} is waiting for {who} on {g}{again}", action=action,
                  options=options, severity=NORMAL, source="okuro-gpu",
                  dedupe_key=f"gpu:blocked:{job}", link=GPU_PAGE, details="\n".join(lines))


def gpu_skipped(job: str, explain: dict, *, at: float, night: str,
                tz: Optional[str] = None) -> Notice:
    """Night rule: a scheduled job that could not run was skipped."""
    j = _job(job)
    cause = gpu_cause(explain)
    why = ("okuro's safety margin left too little GPU memory" if cause == MARGIN
           else "programs were using the GPU memory it needs" if cause == USER_PROGRAMS
           else "okuro's other GPU work held the memory")
    return Notice(headline=f"Skipped {j} tonight: not enough GPU memory",
                  action="Nothing to do. It runs again at its next scheduled time.",
                  severity=INFO, source="okuro-gpu", dedupe_key=f"gpu:skipped:{job}",
                  link=GPU_PAGE, details=(f"Skipped at {clock(at, tz)}: {why}.\n{gpu_reason(explain)}\n"
                           f"Night rule ({night}): scheduled jobs do not wait."))


def gpu_started(job: str, *, gpu=None, waited_s: float = 0.0) -> Notice:
    return Notice(headline=f"{_job(job)} started after waiting {minutes(waited_s)}",
                  action=NOTHING_TO_DO, severity=INFO, source="okuro-gpu",
                  dedupe_key=f"gpu:blocked:{job}", link=GPU_PAGE,
                  details=f"It got {gpu_name(gpu)}." if gpu is not None else "")


def gpu_gave_up(job: str, *, waited_s: float, why: str, explain_text: str = "") -> Notice:
    return Notice(headline=f"{_job(job)} stopped waiting for the GPU after {minutes(waited_s)}",
                  action="Nothing to do, unless you still need it: then start it again.",
                  severity=NORMAL, source="okuro-gpu", dedupe_key=f"gpu:blocked:{job}",
                  link=GPU_PAGE,
                  details="\n".join(x for x in (f"Reason: {plain(why)}.", explain_text) if x))


def gpu_over_reserved(model: str, *, gpu, over_gb: float, why: str = "") -> Notice:
    """A running model grew past what its GPU has room for."""
    return Notice(headline=f"{gpu_name(gpu)} is {gb(over_gb)} over its memory: {_job(model)} grew",
                  action=(f"If {gpu_name(gpu)} slows down or a job fails, unload a model "
                          f"you do not need on okuro's GPU page."),
                  severity=WARNING, source="okuro-gpu", dedupe_key=f"gpu:over:{gpu}:{model}",
                  repeat_after_s=6 * 3600.0, link=GPU_PAGE,
                  details=(f"{_job(model)} now uses more than okuro reserved for it, and nothing idle "
                           f"could be unloaded to make room. The card may fall back to slower "
                           f"memory or run out." + (f"\nWhy: {plain(why)}" if why else "")))


def gpu_config_bad(errors: list[str]) -> Notice:
    n = len(errors or [])
    return Notice(headline=(f"{n} AI program setting{'s' if n != 1 else ''} "
                            "do not fit the GPU" if n != 1 else
                            "An AI program setting does not fit its GPU"),
                  action=("Ask an agent in okuro's Chat to fix the setting; okuro's GPU page "
                          "shows what runs now."),
                  severity=WARNING, source="okuro-gpu", dedupe_key="gpu:config", link=GPU_PAGE,
                  details="\n".join(plain(e) for e in (errors or []))[:1500])


def _asked_for(reasons: Optional[list]) -> str:
    """What made a container ask for a GPU, without its command-line flag
    ("DeviceRequests (--gpus)" → "DeviceRequests") — details stay plain words."""
    out = [re.sub(r"\s*\(--?[\w-]+\)", "", str(r)).strip() for r in reasons or []]
    return ", ".join(r for r in out if r and not r.startswith("-")) or "a GPU"


def docker_gate(*, image: str = "", why: str = "", reasons: Optional[list] = None,
                denied: bool = False, enforcing_now: bool = False, label: str = "") -> Notice:
    """The Docker GPU gate: a container asked for a GPU without a reservation."""
    if enforcing_now:
        return Notice(headline="Docker GPU check is now on: containers need a GPU reservation",
                      action=("Nothing to do. okuro tells you when it blocks a container; "
                              "okuro's GPU page shows what holds each GPU."),
                      severity=INFO, source="okuro-docker-gate", dedupe_key="docker-gate:enforce",
                      link=GPU_PAGE,
                      details=f"A container that asks for a GPU needs the label {label}.")
    name = (image.rsplit("/", 1)[-1] or "a container")[:40]
    if denied:
        return Notice(headline=f"Blocked a container that wanted a GPU: {name}",
                      action=("Start it again with a GPU reservation: ask an agent in okuro's "
                              "Chat. okuro's GPU page shows what holds each GPU."),
                      severity=NORMAL, source="okuro-docker-gate", dedupe_key=f"docker-gate:{image}",
                      repeat_after_s=86400.0, link=GPU_PAGE,
                      details=f"Image: {image}\nWhy: {plain(why)}\nAsked for: {_asked_for(reasons)}")
    return Notice(headline=f"A container used a GPU without a reservation: {name}",
                  action="Nothing to do now (trial period, it was allowed).",
                  severity=INFO, source="okuro-docker-gate", dedupe_key=f"docker-gate:{image}",
                  repeat_after_s=86400.0, link=GPU_PAGE,
                  details=f"Image: {image}\nWhy: {plain(why)}\nAsked for: {_asked_for(reasons)}")


# ---- reminders -----------------------------------------------------------------------

def reminder(what: str, *, urgency: int = 3, audience: str = OWNER, key: str = "",
             notice: Optional[dict] = None) -> Notice:
    """A due reminder. A structured ``notice`` (set by the code that created
    the reminder) wins; free text becomes a plain headline with the full text
    in details. Reminders are never urgent: escalation only makes them louder
    up to ``warning``."""
    if notice:
        try:
            return Notice.from_dict(dict(notice, audience=notice.get("audience") or audience,
                                         dedupe_key=key or notice.get("dedupe_key", ""),
                                         link=notice.get("link") or INBOX_REMINDERS))
        except (TypeError, ValueError):
            pass
    sev = INFO if urgency <= 2 else NORMAL if urgency == 3 else WARNING
    head, rest = scrub(what)
    try:
        return Notice(headline=head, action="Mark it done or snooze it in okuro's Inbox.",
                      details=rest, severity=sev, audience=audience, source="reminder",
                      dedupe_key=key, link=INBOX_REMINDERS)
    except ValueError:
        return Notice(headline="Reminder", action="Mark it done or snooze it in okuro's Inbox.",
                      details=str(what or ""), severity=sev, audience=audience, source="reminder",
                      dedupe_key=key, link=INBOX_REMINDERS)


def quota_used(label: str, window: str, used_pct: float, resets: str) -> Notice:
    level = WARNING if used_pct >= 95 else INFO
    return Notice(headline=f"{label} {window}: {used_pct:.0f}% used",
                  action=(f"Nothing to do. It resets {resets}." if used_pct < 95 else
                          f"Save the bigger tasks for after the reset ({resets})."),
                  severity=level, source="okuro-quota",
                  dedupe_key=f"quota:{label}:{window}", link=BRIDGE_PAGE)


def quota_pace(label: str, window: str, runs_out: str, resets: str) -> Notice:
    return Notice(headline=f"{label} {window} runs out {runs_out} at this pace",
                  action=f"Use it more lightly until it resets {resets}, or let it run out.",
                  severity=NORMAL, source="okuro-quota",
                  dedupe_key=f"quota:{label}:{window}:pace", link=BRIDGE_PAGE)


def for_agents(headline: str, *, action: str = NOTHING_TO_DO, details: str = "",
               source: str = "okuro") -> Notice:
    """A message for the next agent only (bootstrap channel)."""
    head, rest = scrub(headline)
    return Notice(headline=head, action=action, details="\n".join(x for x in (rest, details) if x),
                  audience=AGENT, severity=INFO, source=source)


__all__ = ["BRIDGE_PAGE", "GPU_PAGE", "HEALTH_PANEL", "INBOX_REMINDERS", "INBOX_SIGNALS",
           "KEYRING_PAGE", "LOADING", "MARGIN", "OKURO", "QUEUE", "SERVICES_PAGE",
           "USER_PROGRAMS", "docker_gate", "for_agents",
           "gpu_cause", "gpu_config_bad", "gpu_gave_up", "gpu_over_reserved", "gpu_reason",
           "gpu_skipped", "gpu_started", "gpu_waiting", "quota_pace", "quota_used", "reminder"]
