# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Usage tracking: invocation counts, providers, durations, token usage bound to task identity — and the health causes they imply (fallbacks, paid-call budget).
# index: imports | attribution | token usage (USAGE_FIELDS, usage_from_*) | usage scope (bind_process_scope, usage_scope, current_usage_scope) | def log_invocation | def write_activity_usage | def get_usage | def log_fallback | def health_alerts
# AGENT_HEADER_END -->
"""Usage tracking: invocation counts, providers, durations."""

import json
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone, timedelta
from pathlib import Path
from okuro.db.engine import okuro_home

USAGE_DIR = okuro_home() / "bridge"
USAGE_FILE = USAGE_DIR / "usage.jsonl"

# --- Attribution ------------------------------------------------------------
# Who caused this call. Every row in usage.jsonl used to be an orphan: you could
# see that something spent an opus call at 04:00, but never what. That made the
# daemon registry's declared `kind`/`tier` unverifiable — a task could quietly
# start calling a model and nothing would contradict its "script" label.
#
# The bridge owns this slot rather than the daemon so the dependency points the
# right way (bridge knows nothing about daemon tasks) and so any other caller —
# the orchestrator, the MCP layer — can stamp itself the same way later.
#
# A ContextVar, not os.environ: the daemon runs up to 4 handlers concurrently in
# one process, so a process-global would cross-contaminate. (invoke.py already
# mutates os.environ["MAX_THINKING_TOKENS"] process-wide — a latent race on that
# same pool, untouched here.)
_current_caller: ContextVar[str | None] = ContextVar("okuro_bridge_caller", default=None)


@contextmanager
def attributed_to(caller: str):
    """Stamp every bridge call made in this context with *caller*.

    Must be entered ON the thread that runs the work — a ContextVar set on the
    submitting thread is not copied into a ThreadPoolExecutor worker.
    """
    token = _current_caller.set(caller)
    try:
        yield
    finally:
        # Pool threads are reused; without the reset the next task on this
        # thread would inherit the previous task's name.
        _current_caller.reset(token)


def current_caller() -> str | None:
    """The caller attributed to the current context, if any."""
    return _current_caller.get()


# --- Token usage ------------------------------------------------------------
# Every bridge call records what it consumed, in ONE shape, whichever path ran
# it. Before this, only the streaming path (critic / scorer / decomposer) kept
# tokens — as `.activity.jsonl` result rows — and every non-streaming call
# (compressor, replan review, tailor, decision brief, autopilot, title,
# suggestions, capability harvest) was unmeasurable: execute() returned plain
# stdout and the CLI ran with --no-session-persistence, so no transcript
# existed either.
#
# A provider that reports no usage yields None in every field, NEVER 0: a zero
# is a measurement ("this call cost nothing") and silently pulls every
# average and total down, the way agent_events' zero rows did (memory
# 35477c97). Readers sum only non-null rows and count the null ones.

USAGE_FIELDS = (
    "input_tokens",
    "output_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
    "cost_usd",
)


def empty_usage() -> dict:
    """Usage of a call whose provider reported none: every field unknown."""
    return {k: None for k in USAGE_FIELDS}


def _num(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    return None


def usage_from_claude_result(event: dict) -> dict:
    """Normalize a Claude CLI ``result`` event (``--output-format json`` or the
    terminal ``stream-json`` event) into :data:`USAGE_FIELDS`.

    A field absent from the event stays None. ``model_resolved`` is the model
    the CLI actually billed (``modelUsage`` key), so an alias like ``sonnet``
    can be told apart across CLI upgrades.
    """
    out = empty_usage()
    if not isinstance(event, dict):
        return out
    usage = event.get("usage")
    if isinstance(usage, dict):
        for k in USAGE_FIELDS[:4]:
            out[k] = _num(usage.get(k))
    out["cost_usd"] = _num(event.get("total_cost_usd"))
    model_usage = event.get("modelUsage")
    if isinstance(model_usage, dict) and model_usage:
        out["model_resolved"] = ",".join(sorted(str(m) for m in model_usage))
    return out


def usage_from_openai(body: dict) -> dict:
    """Normalize an OpenAI-compatible ``usage`` block (the local gateway)."""
    out = empty_usage()
    usage = body.get("usage") if isinstance(body, dict) else None
    if not isinstance(usage, dict):
        return out
    out["input_tokens"] = _num(usage.get("prompt_tokens"))
    out["output_tokens"] = _num(usage.get("completion_tokens"))
    details = usage.get("prompt_tokens_details")
    if isinstance(details, dict):
        out["cache_read_input_tokens"] = _num(details.get("cached_tokens"))
    return out


# --- Work identity for usage --------------------------------------------------
# Which task / subtask a bridge call worked for. Resolution order:
#   1. a scope bound in this context (usage_scope) — per-thread, per-call-site
#      detail such as the subtask the engine is finalizing;
#   2. the process scope (bind_process_scope) — the orchestrator engine runs ONE
#      task per process, so it binds that task once and every thread it starts
#      (dispatch pool, title daemon thread) inherits it. A ContextVar alone would
#      not reach those threads;
#   3. okuro.sense.work_identity — a subagent's MCP bridge_invoke served by the
#      shared daemon, where the transport bound the caller's identity.
# The activity sink (``<task_dir>/.activity.jsonl``) only comes from 1 or 2.

_scope: ContextVar[dict | None] = ContextVar("okuro_bridge_usage_scope", default=None)
_process_scope: dict | None = None


def bind_process_scope(task_id: str | None, activity_sink: "Path | str | None" = None) -> dict | None:
    """Bind the task this whole process works for. Returns the previous scope."""
    global _process_scope
    prev = _process_scope
    _process_scope = (
        {"task_id": task_id or None,
         "activity_sink": str(activity_sink) if activity_sink else None}
        if (task_id or activity_sink) else None
    )
    return prev


@contextmanager
def usage_scope(**fields):
    """Narrow the usage identity for this context (e.g. ``subtask_id=...``).

    Fields not given are inherited from the enclosing scope. Enter it on the
    thread that runs the bridge call (ContextVars are per-thread).
    """
    merged = dict(_scope.get() or {})
    merged.update({k: v for k, v in fields.items() if v is not None})
    token = _scope.set(merged)
    try:
        yield
    finally:
        _scope.reset(token)


def current_usage_scope() -> dict:
    """``{task_id, subtask_id, activity_sink}`` for the current call; None = unknown."""
    out = {"task_id": None, "subtask_id": None, "activity_sink": None}
    for layer in (_process_scope, _scope.get()):
        if layer:
            out.update({k: v for k, v in layer.items() if v is not None})
    if out["task_id"] is None:
        try:
            from okuro.sense.work_identity import resolve_work_identity

            ident = resolve_work_identity()
        except Exception:  # noqa: BLE001 — identity is telemetry, never fatal
            ident = None
        if ident is not None:
            out["task_id"] = ident.task_id or None
            if out["subtask_id"] is None:
                out["subtask_id"] = ident.subtask_id
    return out


def log_invocation(
    provider: str,
    model: str,
    duration: float,
    success: bool,
    capability: str | None = None,
    fallback_from: str | None = None,
    usage: dict | None = None,
    origin: str | None = None,
    scope: dict | None = None,
    label: str | None = None,
    params_dropped: list[str] | None = None,
    params_required: list[str] | None = None,
    incomplete: str | None = None,
) -> dict:
    """Log an invocation to the usage file.

    ``fallback_from`` names the preferred provider this call was meant for
    when it ran on a fallback instead (see :func:`log_fallback`).

    ``usage`` is the call's normalized token usage (:data:`USAGE_FIELDS`);
    None or a missing field is written as null — unknown, never zero.
    ``origin`` is the code that made the call (module:function chain outside
    the bridge); ``scope`` the work identity (:func:`current_usage_scope`);
    ``label`` the activity label the caller tagged the call with, if any.
    ``params_dropped`` names the requested parameters the route did not
    honour (okuro.bridge.params) — a drop is never silent;
    ``params_required`` the ones the caller required.
    ``incomplete`` names why the answer was not a whole one (overloaded /
    cut_off / empty — okuro.bridge.incomplete); absent on a whole answer.
    """
    USAGE_DIR.mkdir(parents=True, exist_ok=True)

    entry = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "provider": provider,
        "model": model,
        "capability": capability,
        "duration": duration,
        "success": success,
        # None for calls made outside an attributed context (interactive use,
        # engine subprocesses — which have their own process and so never see
        # this ContextVar). Readers must treat absence as "unknown", never as
        # "nobody".
        "caller": _current_caller.get(),
    }
    if fallback_from:
        entry["fallback_from"] = fallback_from
    u = usage or {}
    for k in USAGE_FIELDS:
        entry[k] = u.get(k)
    if u.get("model_resolved"):
        entry["model_resolved"] = u["model_resolved"]
    sc = scope or {}
    entry["task_id"] = sc.get("task_id")
    entry["subtask_id"] = sc.get("subtask_id")
    if origin:
        entry["origin"] = origin
    if label:
        entry["label"] = label
    if params_dropped:
        entry["params_dropped"] = list(params_dropped)
    if params_required:
        entry["params_required"] = list(params_required)
    if incomplete:
        entry["incomplete"] = incomplete

    with open(USAGE_FILE, "a") as f:
        f.write(json.dumps(entry) + "\n")

    return entry


def write_activity_usage(
    sink: "Path | str",
    *,
    usage: dict | None,
    success: bool,
    duration: float,
    label: str,
    role: str | None,
    provider: str,
    model: str,
    work_subtask_id: str | None = None,
) -> dict | None:
    """Append a ``type=result`` row to a task's ``.activity.jsonl``.

    Same keys as the streaming path's result row (dispatcher
    ``_normalize_event_claude``), so one reader covers critic, scorer,
    decomposer AND the non-streaming engine calls: the component is the
    ``subtask_id`` label (``bridge:<module>`` here), the true subtask — when
    known — is ``work_subtask_id``. Unknown fields are null, not 0.
    Best-effort: never raises.
    """
    u = usage or {}
    row = {
        # Naive UTC, the format every other .activity.jsonl writer uses.
        "ts": datetime.now(timezone.utc).replace(tzinfo=None).isoformat(),
        "type": "result",
        "success": bool(success),
        "duration_ms": int(round((duration or 0.0) * 1000)),
        "cost_usd": u.get("cost_usd"),
        "input_tokens": u.get("input_tokens"),
        "output_tokens": u.get("output_tokens"),
        "cache_read_input_tokens": u.get("cache_read_input_tokens"),
        "cache_creation_input_tokens": u.get("cache_creation_input_tokens"),
        "provider": provider,
        "model": u.get("model_resolved") or model,
        "source": "bridge",
        "subtask_id": label,
    }
    if role:
        row["role"] = role
    if work_subtask_id:
        row["work_subtask_id"] = work_subtask_id
    try:
        with open(sink, "a") as f:
            f.write(json.dumps(row) + "\n")
    except OSError:
        return None
    return row


def get_usage(period: str = "today") -> dict:
    """Get usage stats for a period (today, week, month, all)."""
    if not USAGE_FILE.exists():
        return {"period": period, "invocations": 0, "by_provider": {}}

    now = datetime.now(timezone.utc)
    cutoff_map = {
        "today": now.replace(hour=0, minute=0, second=0, microsecond=0),
        "week": now - timedelta(days=7),
        "month": now - timedelta(days=30),
        "all": datetime.min.replace(tzinfo=timezone.utc),
    }
    cutoff = cutoff_map.get(period, cutoff_map["today"])

    entries = []
    with open(USAGE_FILE) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
                ts = datetime.fromisoformat(entry["ts"])
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=timezone.utc)
                if ts >= cutoff:
                    entries.append(entry)
            except (json.JSONDecodeError, KeyError, ValueError):
                continue

    by_provider = {}
    for e in entries:
        prov = e.get("provider", "unknown")
        if prov not in by_provider:
            by_provider[prov] = {"count": 0, "total_duration": 0.0}
        by_provider[prov]["count"] += 1
        by_provider[prov]["total_duration"] = round(
            by_provider[prov]["total_duration"] + e.get("duration", 0), 2
        )

    return {
        "period": period,
        "invocations": len(entries),
        "by_provider": by_provider,
    }


# --- Health causes ----------------------------------------------------------
# A capability that runs on anything but its preferred provider is recorded
# here, never only logged — local gateway passed over for a paid CLI
# (config `prefer_local`) or the paid CLI passed over for the local gateway
# (config `fallback_local`: CLI not signed in, out of quota, call failed): on 2026-10-05 a week of cortex purpose calls (5,377, 20.2 h, 74% of
# all claude use) had been on haiku for five months because a temporary route
# outlived its reason and nothing said so. Both causes below feed
# okuro.system.health_alerts, the one source for the web UI and the push.

FALLBACK_FILE = USAGE_DIR / "fallbacks.jsonl"
#: A fallback stays a cause this long after the last one — long enough for the
#: health push (two consecutive 5-min polls) to see a one-call blip.
FALLBACK_ALERT_WINDOW_S = 15 * 60
#: Paid (non-local) calls one attributed caller may make in 24 h before it is a
#: cause. Measured 2026-09-28..10-05: commitment-infer ~63/day, distill-lessons
#: ~11/day, cortex ~770/day (the defect this guards against).
PAID_CALLS_PER_CALLER_PER_DAY = 300
_TAIL_BYTES = 4_000_000
LOCAL_PROVIDER = "local"


def log_fallback(capability: str | None, preferred: str, used: str, reason: str,
                 *, refused: bool = False,
                 cannot_honour: list[str] | None = None) -> None:
    """Record that ``capability`` ran on ``used`` instead of ``preferred``.

    ``refused``: the background spend guard refused the paid call
    (okuro.bridge.spend_guard) — the bound working, not the provider breaking.
    ``cannot_honour``: ``preferred`` could not honour these parameters the
    caller required (okuro.bridge.params) — routing doing its job, not a fault.
    """
    USAGE_DIR.mkdir(parents=True, exist_ok=True)
    row = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "capability": capability,
        "preferred": preferred,
        "used": used,
        "reason": str(reason)[:300],
        "caller": _current_caller.get(),
    }
    if refused:
        row["refused"] = True
    if cannot_honour:
        row["cannot_honour"] = list(cannot_honour)
    try:
        with open(FALLBACK_FILE, "a") as f:
            f.write(json.dumps(row) + "\n")
    except OSError:
        pass


def _tail_rows(path: Path, since: datetime) -> list[dict]:
    if not path.is_file():
        return []
    rows: list[dict] = []
    with open(path, "rb") as f:
        size = path.stat().st_size
        if size > _TAIL_BYTES:
            f.seek(size - _TAIL_BYTES)
            f.readline()
        for raw in f:
            try:
                row = json.loads(raw)
                ts = datetime.fromisoformat(row["ts"])
            except (ValueError, KeyError, TypeError):
                continue
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            if ts >= since:
                rows.append(row)
    return rows


def health_alerts(now: datetime | None = None) -> list:
    """Causes for okuro.system.health_alerts. [] when healthy.

    - ``bridge-fallback:<capability>`` — a capability ran on its fallback
      instead of its preferred provider (either direction) within the last
      FALLBACK_ALERT_WINDOW_S; clears by itself once calls run on the
      preferred provider again. A warning when a provider failed; ``info``
      when every fallback in the window was a spend-guard refusal — the
      budget doing its job, nothing to fix.
    - ``bridge-paid-budget:<caller>`` — an attributed caller made more than
      PAID_CALLS_PER_CALLER_PER_DAY non-local calls in 24 h.
    """
    from collections import Counter, defaultdict

    from okuro.system.health_alerts import Alert

    now = now or datetime.now(timezone.utc)
    alerts: list = []

    recent = _tail_rows(FALLBACK_FILE, now - timedelta(seconds=FALLBACK_ALERT_WINDOW_S))
    by_cap: dict[str, list[dict]] = defaultdict(list)
    for row in recent:
        by_cap[row.get("capability") or "default"].append(row)
    for cap, rows in sorted(by_cap.items()):
        failed = [r for r in rows if not r.get("refused") and not r.get("cannot_honour")]
        if not failed and rows[-1].get("cannot_honour"):
            last = rows[-1]
            needed = ", ".join(last["cannot_honour"])
            alerts.append(Alert(
                key=f"bridge-fallback:{cap}",
                severity="info",
                title=f"{cap} calls ran on {last.get('used')}: {last.get('preferred')} "
                      f"cannot honour {needed}, which the caller requires",
                fix=f"Nothing broken. To run {cap} on a provider that honours {needed} "
                    "directly, point its routing entry there in the inference block of "
                    "~/.okuro/config.yaml",
                detail=f"{len(rows)} call(s) in the last {FALLBACK_ALERT_WINDOW_S // 60} min; "
                       f"last reason: {last.get('reason', '')}",
                count=len(rows),
                items=[f"{n}× {r}" for r, n in
                       Counter(r.get("reason", "") for r in rows).most_common(5)],
            ))
            continue
        if not failed:
            last = rows[-1]
            alerts.append(Alert(
                key=f"bridge-fallback:{cap}",
                severity="info",
                title=f"{cap} calls ran on {last.get('used')}: "
                      f"background {last.get('preferred')} budget reached",
                fix="Nothing to do — paid calls resume with the next run or UTC day. "
                    "To allow more, raise inference.background_budget in ~/.okuro/config.yaml",
                detail=f"{len(rows)} call(s) in the last {FALLBACK_ALERT_WINDOW_S // 60} min; "
                       f"last reason: {last.get('reason', '')}",
                count=len(rows),
                items=[f"{n}× {r}" for r, n in
                       Counter(r.get("reason", "") for r in rows).most_common(5)],
            ))
            continue
        rows = failed
        last = rows[-1]
        reasons = Counter(r.get("reason", "") for r in rows)
        preferred = last.get("preferred") or LOCAL_PROVIDER
        if preferred == LOCAL_PROVIDER:
            title = f"{cap} calls ran on {last.get('used')} instead of the local gateway"
            fix = ("Check the process that hosts the gateway on 127.0.0.1:13337 "
                   "(`okuro gpu gateway where`: okuro-gpu or okuro-daemon): "
                   "systemctl --user status okuro-gpu okuro-daemon; `okuro models` lists "
                   "the activated local models")
        else:
            title = f"{cap} calls ran on {last.get('used')} instead of {preferred}"
            fix = (f"Check the {preferred} CLI — signed in, quota left: run "
                   f"`{preferred} -p ok` in a shell; the reason below is its last error")
        alerts.append(Alert(
            key=f"bridge-fallback:{cap}",
            severity="warning",
            title=title,
            fix=fix,
            detail=f"{len(rows)} call(s) in the last {FALLBACK_ALERT_WINDOW_S // 60} min; "
                   f"last reason: {last.get('reason', '')}",
            count=len(rows),
            items=[f"{n}× {r}" for r, n in reasons.most_common(5)],
        ))

    usage = _tail_rows(USAGE_FILE, now - timedelta(days=1))
    paid = Counter(
        r.get("caller") for r in usage
        if r.get("caller") and r.get("provider") != LOCAL_PROVIDER
    )
    for caller, n in sorted(paid.items()):
        if n <= PAID_CALLS_PER_CALLER_PER_DAY:
            continue
        models = Counter(
            f"{r.get('provider')}/{r.get('model')} ({r.get('capability')})"
            for r in usage
            if r.get("caller") == caller and r.get("provider") != LOCAL_PROVIDER
        )
        alerts.append(Alert(
            key=f"bridge-paid-budget:{caller}",
            severity="warning",
            title=f"{caller} made {n} paid model calls in 24 h "
                  f"(budget {PAID_CALLS_PER_CALLER_PER_DAY})",
            fix=f"Find what makes {caller} call this often — repeat calls for the same "
                f"input: ~/.okuro/bridge/usage.jsonl rows with caller={caller} per hour, "
                "and for cortex ~/.okuro/cortex/enrichment.jsonl rows per file "
                "(the same file again = a churn loop)",
            detail=", ".join(f"{n}× {m}" for m, n in models.most_common(3)),
            count=n,
        ))
    return alerts
