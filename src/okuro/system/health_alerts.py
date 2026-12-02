# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The ONE aggregated "is okuro running as it should" answer — causes,
#   not symptoms, each with the one action that fixes it. Read by
#   GET /api/health/alerts; rendered by the web UI's system bar + launch toast.
# index:
#   imports
#   class Alert
#   def _keyring_alert
#   def _repo_alerts
#   def _mcp_server_alerts
#   def _unit_alerts        (okuro's core units down)
#   def _systemd_snapshot   (failed units + timers, user AND system scope)
#   def _ignore_rules       (health.ignore_units — each with a reason)
#   def _failed_unit_alerts (grouped by cause: mount family, not-found, prefix+result)
#   def _timer_alerts       (no success in TIMER_MISSES x the interval; last run skipped)
#   def _stopped_timer_alerts (enabled but not running, or past its own schedule)
#   def _usual_duration     (a running task's last good duration)
#   def _daemon_task_alerts (hung · slow · timed out · failing · skipping)
#   DETECTORS
#   def collect_alerts
#   def _abandoned_worktree_alerts (never-committed worktrees idle > N days)
#   def _main_red_alerts   (ids the watch after merge confirmed red on main)
#   def _agy_hook_alerts   (agy tool calls refused by a hook with no reason)
#   def _cold_read_alerts  (model bytes loaded from the RAID — ai_models.cold_reads)
#   EXTRA_DETECTORS        (bridge fallbacks + paid budget, cortex purpose churn,
#                           abandoned worktrees, main red, agy hook refusals,
#                           cold reads)
# AGENT_HEADER_END -->
"""Health alerts — what is out of order in okuro right now, by CAUSE.

Owner rule (memory ee2c0132, 2026-10-05): he must be told, clearly and on
launch, whenever okuro is not running as it should. Before this, every one of
the states below was detectable SOMEWHERE (a daemon log line, a repo row, a
`systemctl` listing) and reached him only when an agent happened to relay it.

ALERT ON CAUSES, NEVER ON SYMPTOMS (convention 9b7b89ac). A locked keyring
that leaves 13 repos in error is ONE alert carrying a count, not 14. A
symptom is folded under its cause only where the link is genuinely causal —
proven by the symptom's own error text — because a false dependency hides real
incidents behind an unrelated one.

HEALTHY IS SILENT. Each detector returns [] when its subject is fine, and
`collect_alerts` returns an empty list then. Nothing here persists state: an
alert exists exactly as long as its cause does, so it clears itself the moment
the cause is fixed.

Every detector is wrapped — a detector that raises is reported as one alert
about itself rather than taking the whole answer (or /api/health/alerts) down.
"""

from __future__ import annotations

import re
import subprocess
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Literal, Optional

#: error = broken, warning = needs attention, info = worth knowing, nothing is
#: wrong (a chore such as reconnecting stale sessions): listed in the bell's
#: panel, never in its count, never pushed.
Severity = Literal["error", "warning", "info"]
#: Most severe first — the panel order and the triage "it got worse" rank.
SEVERITY_ORDER = {"error": 0, "warning": 1, "info": 2}


@dataclass
class Alert:
    """One cause. `key` is stable across polls so a UI can tell new from known."""

    key: str
    severity: Severity
    title: str
    #: the one action that fixes it — a command to run, or what to do
    fix: str
    detail: str = ""
    #: how many symptoms this cause produced (repos, servers, units)
    count: int = 1
    #: the symptoms themselves, short, for the expanded view
    items: list[str] = field(default_factory=list)
    #: an in-app route where the fix happens, when there is one
    href: Optional[str] = None


# ---------------------------------------------------------------------------
# Keyring
# ---------------------------------------------------------------------------

# A repo error that names a locked/unanswering keyring. Matched on the
# KeyringLockedError message (keyring/storage.py: "Master password not found:
# Secrets locked — …" / "Secrets unavailable — the OS keyring is not answering").
_KEYRING_SYMPTOM_RE = re.compile(
    r"Master password not found|Secrets locked|Secrets unavailable|OS keyring is not answering",
    re.I,
)


def _keyring_alert(secrets: dict, repo_symptoms: int) -> list[Alert]:
    if not secrets.get("locked"):
        return []
    unresponsive = secrets.get("state") == "unresponsive"
    hint = secrets.get("hint") or ""
    # The hint is "<what> — run: <command>" or "<what> — <instruction>"; the
    # part after the dash is the fix, the part before it is the title.
    fix = hint.split(" — ", 1)[1] if " — " in hint else (hint or "unlock the OS keyring")
    if fix.startswith("run: "):
        fix = fix[len("run: "):]
    items = [f"{repo_symptoms} repo(s) cannot sync until it is open"] if repo_symptoms else []
    return [Alert(
        key="keyring",
        severity="error",
        title="OS keyring not answering" if unresponsive else "OS keyring locked",
        fix=fix,
        detail="okuro cannot read its secrets: the web API, repo sync and every "
               "credentialed tool are blocked. It recovers by itself once unlocked.",
        count=1 + repo_symptoms,
        items=items,
    )]


# ---------------------------------------------------------------------------
# Managed repos
# ---------------------------------------------------------------------------

_AUTH_PREFIX_RE = re.compile(r"^AUTH — credential '([^']*)' rejected by (\S+)")


def _repo_rows() -> list[dict]:
    from okuro.db import get_db

    rows = get_db().fetchall(
        "SELECT id, name, url, token_key, error FROM managed_repos WHERE status = 'error'"
    )
    return [dict(r) for r in rows]


def _host(url: str) -> str:
    m = re.match(r"^[a-z]+://(?:[^@/]+@)?([^/:]+)", url or "")
    return m.group(1) if m else "?"


def _repo_alerts(rows: list[dict], keyring_locked: bool) -> tuple[list[Alert], int]:
    """(alerts, keyring_symptom_count). Repos are grouped by cause:

    * keyring text + keyring locked now  -> folded under the keyring alert
    * keyring text, keyring open again   -> ONE "sync again" alert (the cause is
      gone; the rows just have not been retried)
    * credential rejected                -> ONE alert per credential + host
    * anything else                      -> ONE alert listing them
    """
    keyring_rows, stale_keyring_rows, other_rows = [], [], []
    auth: dict[tuple[str, str], list[str]] = {}
    for r in rows:
        err = r.get("error") or ""
        if _KEYRING_SYMPTOM_RE.search(err):
            (keyring_rows if keyring_locked else stale_keyring_rows).append(r["id"])
            continue
        m = _AUTH_PREFIX_RE.match(err)
        if m:
            auth.setdefault((m.group(1), m.group(2)), []).append(r["id"])
            continue
        from okuro.repos.lifecycle import _AUTH_FAIL_RE

        if _AUTH_FAIL_RE.search(err):
            cred = r.get("token_key") or "anonymous"
            auth.setdefault((cred, _host(r.get("url") or "")), []).append(r["id"])
            continue
        other_rows.append(r)

    alerts: list[Alert] = []
    for (cred, host), ids in sorted(auth.items()):
        alerts.append(Alert(
            key=f"repo-auth:{cred}@{host}",
            severity="error",
            title=f"{host} rejects credential '{cred}'",
            fix=f"Renew the token or re-grant its repo permission on {host}, store it "
                f"with `okuro keys set {cred}`, then sync the repos again.",
            detail=f"{len(ids)} managed repo(s) cannot sync or be indexed.",
            count=len(ids),
            items=ids,
            href="/know/repos",
        ))
    if stale_keyring_rows:
        alerts.append(Alert(
            key="repo-keyring-stale",
            severity="warning",
            title="Repos failed while the keyring was locked",
            fix="The keyring is open again — sync these repos once.",
            detail=f"{len(stale_keyring_rows)} repo(s) still carry the error from the lock.",
            count=len(stale_keyring_rows),
            items=stale_keyring_rows,
            href="/know/repos",
        ))
    if other_rows:
        alerts.append(Alert(
            key="repo-error",
            severity="warning",
            title=f"{len(other_rows)} managed repo(s) in error",
            fix="Open Repos and read each error; sync once the cause is fixed.",
            count=len(other_rows),
            items=[f"{r['id']}: {(r.get('error') or '')[:120]}" for r in other_rows],
            href="/know/repos",
        ))
    return alerts, len(keyring_rows)


# ---------------------------------------------------------------------------
# okuro MCP server processes (one per agent session, a child of its client).
# Since relay P3 most of them are relay SHIMS that run no okuro tool code; the
# tools run in okuro-daemon, which a deploy restarts. The "stale" test below
# cannot tell a shim from an in-process server (same command line), so it
# also lists shims — an open point of relay P6, not a correct finding.
# ---------------------------------------------------------------------------

def _newest_source_mtime(root: Path) -> float:
    """Newest mtime of any .py under src/okuro — the code a server imports."""
    newest = 0.0
    for p in (root / "src" / "okuro").rglob("*.py"):
        try:
            m = p.stat().st_mtime
        except OSError:
            continue
        if m > newest:
            newest = m
    return newest


def _mcp_server_alerts(servers: list[dict], newest_src: float) -> list[Alert]:
    """Servers running code older than disk, and servers whose client is gone.

    STALE here means "okuro source changed on disk after this server started" —
    the same question the per-session strict-freshness gate answers from
    inside the process, asked from outside it. From outside, the server's own
    import set is unknowable, so any changed `src/okuro/**.py` counts; that is
    the only approximation in this file, and it errs toward telling him.

    A RELAY SHIM is never stale: it runs no okuro tool code, and a merge
    restarts the daemon under it, so "/mcp reconnect" is advice it does not
    need. Only an orphaned shim is reported (its client is gone).
    """
    stale, orphan = [], []
    for s in servers:
        started = s.get("create_time") or 0.0
        shim = s.get("kind") == "relay-shim"
        label = (f"pid {s['pid']} · {s.get('parent_name') or 'no client'} · "
                 f"started {time.strftime('%H:%M', time.localtime(started))}"
                 if started else f"pid {s['pid']}")
        if shim:
            label += " · relay shim"
        if s.get("classification") == "orphan":
            orphan.append((s["pid"], label))
        elif not shim and newest_src and started and newest_src > started:
            stale.append((s["pid"], label))

    alerts: list[Alert] = []
    if stale:
        n = len(stale)
        alerts.append(Alert(
            key="mcp-stale",
            # Every merge produces this and `/mcp reconnect okuro` clears it —
            # it is a chore, not a fault: info (owner, 2026-10-13).
            severity="info",
            title=f"{n} agent session(s) run okuro code older than disk",
            fix="/mcp reconnect okuro — in each listed session",
            detail="okuro changed on disk after these sessions started. Their okuro "
                   "tools refuse or answer from old code until reconnected.",
            count=n,
            items=[lbl for _, lbl in stale],
        ))
    if orphan:
        pids = " ".join(str(p) for p, _ in orphan)
        alerts.append(Alert(
            key="mcp-orphan",
            severity="warning",
            title=f"{len(orphan)} okuro MCP server(s) left behind by a closed client",
            fix=f"kill {pids}",
            detail="Their client exited without stopping them; they hold memory "
                   "and serve frozen code to nobody.",
            count=len(orphan),
            items=[lbl for _, lbl in orphan],
        ))
    return alerts


# ---------------------------------------------------------------------------
# systemd — okuro's core units, every failed unit on the host, silent timers
# ---------------------------------------------------------------------------

#: Units okuro cannot work without. The orchestrator is not listed: it is the
#: process answering this request. The health-watch timer is the out-of-process
#: check that pushes "the daemon is down" (okuro.system.health_push) — stopped,
#: nothing would tell him when the daemon dies.
_CORE_SERVICES = ("okuro-daemon.service", "okuro-embed.service", "okuro-health-watch.timer")

USER, SYSTEM = "user", "system"


def _systemctl(*args: str, scope: str = USER) -> Optional[str]:
    """Read-only systemctl. The system scope needs no privilege for list/show."""
    argv = ["systemctl", *(["--user"] if scope == USER else []), *args]
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.stdout if proc.returncode in (0, 3) else None


def _unit_states() -> dict[str, str]:
    """{unit: active_state} for every loaded okuro-* unit, or {} without systemd."""
    out = _systemctl("list-units", "--all", "--no-legend", "--plain", "okuro-*")
    states: dict[str, str] = {}
    for line in (out or "").splitlines():
        parts = line.split()
        if len(parts) >= 3:
            states[parts[0]] = parts[2]
    return states


def _unit_alerts(states: dict[str, str]) -> list[Alert]:
    """okuro's core units not running. FAILED units — okuro's and every other
    one on the host — are `_failed_unit_alerts`."""
    alerts: list[Alert] = []
    for unit in _CORE_SERVICES:
        st = states.get(unit)
        if st is not None and st not in ("active", "activating", "reloading", "failed"):
            alerts.append(Alert(
                key=f"unit-down:{unit}",
                severity="error",
                title=f"{unit} is not running ({st})",
                fix=f"systemctl --user start {unit}",
            ))
    return alerts


_SHOW_PROPS = ("Id,LoadState,ActiveState,SubState,Result,ExecMainStatus,"
               "ExecMainExitTimestamp,ExecMainStartTimestamp")


#: Of the TIMER unit itself: is it running, is it meant to, did it ever start.
_TIMER_PROPS = ("Id,ActiveState,UnitFileState,FragmentPath,InactiveExitTimestamp,"
                "ConditionResult,ConditionTimestamp")


def _show(units: list[str], scope: str, props: str = _SHOW_PROPS) -> dict[str, dict]:
    """`systemctl show` for many units in one call → {unit: {prop: value}}."""
    if not units:
        return {}
    out = _systemctl("show", f"--property={props}", "--timestamp=unix", *units,
                     scope=scope) or ""
    props: dict[str, dict] = {}
    for block in out.split("\n\n"):
        rec = dict(ln.split("=", 1) for ln in block.splitlines() if "=" in ln)
        if rec.get("Id"):
            props[rec["Id"]] = rec
    return props


def _systemd_snapshot() -> dict:
    """Both scopes: {"failed": [unit record], "timers": [timer record]}.

    A unit record: {unit, scope, load, active, result, status}. A timer
    record: {timer, service, scope, last, next (epoch s), the service's show
    properties, and the timer's own under "timer_props"}. `list-timers --all`
    lists every LOADED timer, stopped ones included (next = 0); a disabled
    timer that is not loaded is not listed. Empty lists when systemd does
    not answer."""
    import json

    failed, timers = [], []
    for scope in (USER, SYSTEM):
        out = _systemctl("list-units", "--failed", "--all", "--no-legend", "--plain",
                         scope=scope)
        names = [ln.split()[0] for ln in (out or "").splitlines() if ln.split()]
        shown = _show(names, scope)
        for n in names:
            rec = shown.get(n, {})
            failed.append({"unit": n, "scope": scope, "load": rec.get("LoadState", ""),
                           "active": rec.get("ActiveState", "failed"),
                           "result": rec.get("Result", ""),
                           "status": rec.get("ExecMainStatus", "")})
        raw = _systemctl("list-timers", "--all", "--output=json", "--no-pager", scope=scope)
        try:
            rows = json.loads(raw) if raw else []
        except ValueError:
            rows = []
        rows = [r for r in rows if isinstance(r, dict) and r.get("activates")]
        svc = _show([r["activates"] for r in rows], scope)
        own = _show([r["unit"] for r in rows if r.get("unit")], scope, _TIMER_PROPS)
        for r in rows:
            timers.append({"timer": r.get("unit"), "service": r["activates"], "scope": scope,
                           "last": (r.get("last") or 0) / 1e6, "next": (r.get("next") or 0) / 1e6,
                           **{k: v for k, v in svc.get(r["activates"], {}).items()},
                           "timer_props": own.get(r.get("unit"), {})})
    return {"failed": failed, "timers": timers}


# ---- the owner's explicit "this one is meant to be dead" list ---------------

def _ignore_rules() -> list[dict]:
    """``health.ignore_units`` in this install's config.yaml::

        health:
          ignore_units:
            - unit: dailyaidecheck.service     # a glob is fine: mnt-old-*.mount
              reason: AIDE removed 2026-10-05; unit file gone on purpose

    An entry without a reason is NOT honoured: ignoring is a decision, and a
    decision without a why is how a real failure gets hidden for months."""
    from okuro.system.port_registry import read_config

    rows = ((read_config() or {}).get("health") or {}).get("ignore_units") or []
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def _ignored(unit: str, rules: list[dict]) -> bool:
    from fnmatch import fnmatchcase

    return any(str(r.get("reason") or "").strip() and fnmatchcase(unit, str(r.get("unit") or ""))
               for r in rules)


def _ignore_rule_alerts(rules: list[dict]) -> list[Alert]:
    bad = [str(r.get("unit") or "?") for r in rules if not str(r.get("reason") or "").strip()]
    if not bad:
        return []
    return [Alert(
        key="health-ignore-no-reason",
        severity="warning",
        title=f"{len(bad)} ignored unit(s) in okuro's config have no reason — still alerting",
        fix="Add `reason:` to each entry under health.ignore_units in ~/.okuro/config.yaml",
        count=len(bad),
        items=bad,
    )]


# ---- failed units, grouped by cause ----------------------------------------

def _unescape(segment: str) -> str:
    return re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), segment)


def _mount_path(unit: str) -> str:
    """`mnt-nas-Media\\x20Library.mount` → `/mnt/nas/Media Library` (systemd's
    path escaping: `-` is `/`, `\\xNN` a literal byte)."""
    return "/" + "/".join(_unescape(s) for s in unit[: -len(".mount")].split("-"))


def _journal_cmd(unit: str, scope: str) -> str:
    q = f"'{unit}'" if " " in unit or "\\" in unit else unit
    return f"journalctl {'--user ' if scope == USER else ''}-u {q} -n 50"


def _reset_cmd(units: list[str], scope: str) -> str:
    q = " ".join(f"'{u}'" if "\\" in u or " " in u else u for u in units)
    return (f"systemctl --user reset-failed {q}" if scope == USER
            else f"sudo systemctl reset-failed {q}")


def _failed_unit_alerts(failed: list[dict], rules: list[dict]) -> list[Alert]:
    """Every failed unit on the host (both scopes), ONE alert per cause:

    * mounts under one parent directory → one cause (the source behind them
      is unreachable: one NAS down fails all its shares)
    * a unit whose file is gone (not-found) → its own cause, with the way to
      say "meant to be gone" (reset it, or the ignore list with a reason)
    * units sharing a name prefix AND the same result/exit status → one cause
    * anything else → one alert per unit

    Wording describes the UNIT, never the capability its name suggests
    (memory 2665580c: a failed "backup" unit was a legacy duplicate while
    the real backup ran fine)."""
    alerts: list[Alert] = []
    mounts: dict[tuple, list[str]] = {}
    groups: dict[tuple, list[dict]] = {}
    for u in failed:
        name, scope = u["unit"], u.get("scope", USER)
        if _ignored(name, rules):
            continue
        if u.get("load") == "not-found":
            alerts.append(Alert(
                key=f"unit-failed:{name}",
                severity="warning",
                title=f"{name} failed and its unit file no longer exists",
                fix=(f"If it is meant to be gone: {_reset_cmd([name], scope)} — or list it under "
                     "health.ignore_units in ~/.okuro/config.yaml with a reason."),
                detail="systemd still remembers a failed run of a unit that is no longer installed.",
                items=[f"{scope} unit"],
            ))
            continue
        if name.endswith(".mount"):
            parent = _mount_path(name).rsplit("/", 1)[0] or "/"
            mounts.setdefault((scope, parent), []).append(name)
            continue
        stem = name.rsplit(".", 1)[0]
        prefix = stem.rsplit("-", 1)[0] if "-" in stem else stem
        sig = (u.get("result") or "", str(u.get("status") or ""))
        groups.setdefault((scope, prefix, sig), []).append(u)

    for (scope, parent), units in sorted(mounts.items()):
        paths = [_mount_path(n) for n in sorted(units)]
        n = len(units)
        alerts.append(Alert(
            key=f"mount-failed:{parent}",
            severity="error",
            title=(f"{n} mounts under {parent} failed" if n > 1 else f"Mount {paths[0]} failed"),
            fix=(f"Make the source behind {parent} reachable, then: "
                 + ("sudo " if scope == SYSTEM else "")
                 + f"systemctl {'--user ' if scope == USER else ''}restart "
                 + " ".join(f"'{u}'" for u in sorted(units))),
            detail="One cause: they share a parent, so the source they mount from "
                   "(a NAS, a disk) is most likely unreachable. "
                   f"First error: {_journal_cmd(sorted(units)[0], scope)}",
            count=n,
            items=paths,
        ))
    for (scope, prefix, sig), units in sorted(groups.items()):
        names = sorted(u["unit"] for u in units)
        why = f"{sig[0] or 'failed'}" + (f", exit status {sig[1]}" if sig[1] not in ("", "0") else "")
        if len(names) == 1:
            name = names[0]
            alerts.append(Alert(
                key=f"unit-failed:{name}",
                severity="error",
                title=f"{name} failed" + ("" if scope == USER else " (system unit)"),
                fix=_journal_cmd(name, scope),
                detail=(f"Its last run failed ({why}). Read why, fix it, then clear the mark: "
                        f"{_reset_cmd([name], scope)}"),
            ))
            continue
        alerts.append(Alert(
            key=f"unit-failed:{scope}:{prefix}-*",
            severity="error",
            title=f"{len(names)} {prefix}-* units failed the same way ({why})",
            fix=_journal_cmd(names[0], scope),
            detail=(f"Same name prefix and the same result — read one, it likely explains all. "
                    f"Then: {_reset_cmd(names, scope)}"),
            count=len(names),
            items=names,
        ))
    return alerts


# ---- timers whose job has not succeeded for a long time ---------------------

#: A timer's service with no success for TIMER_MISSES x its interval is a
#: cause even when the unit is not marked failed (reset by hand, or never ran).
TIMER_MISSES = 3


def _epoch(value) -> Optional[float]:
    v = str(value or "").strip()
    if v.startswith("@"):
        try:
            return float(v[1:]) or None
        except ValueError:
            return None
    return None


def _timer_alerts(timers: list[dict], failed_units: set[str], rules: list[dict],
                  now: float) -> list[Alert]:
    from okuro.system.job_status import EXIT_SKIPPED

    alerts: list[Alert] = []
    for t in timers:
        svc, scope = str(t.get("service") or ""), t.get("scope", USER)
        last, nxt = float(t.get("last") or 0), float(t.get("next") or 0)
        if not svc or svc in failed_units or _ignored(svc, rules) or _ignored(str(t.get("timer")), rules):
            continue                      # the failed-unit alert carries it
        if t.get("ActiveState") in ("activating", "active", "deactivating"):
            continue                      # running now
        # Before the schedule check: a skip is news however the run started
        # (timer, `systemctl start`, a catch-up after boot).
        if (t.get("Result") == "success" and str(t.get("ExecMainStatus")) == str(EXIT_SKIPPED)
                and _epoch(t.get("ExecMainStartTimestamp"))):
            # okuro.system.job_status: exit 75 under SuccessExitStatus=75 is
            # "skipped its real work" — not failed, and not done either.
            alerts.append(Alert(
                key=f"timer-skipped:{svc}",
                severity="warning",
                title=f"{svc} skipped its work at its last run",
                fix=_journal_cmd(svc, scope),
                detail="It exited 75 (skipped: a precondition was missing). systemd counts "
                       "that as success, so nothing else shows it. The journal names the "
                       "missing precondition.",
                items=[f"{scope} timer {t.get('timer')}"],
            ))
            continue
        if not last or not nxt or nxt <= last:
            continue                      # not scheduled, or never fired: no claim
        interval = nxt - last
        # Result, not the raw exit status: Result honours SuccessExitStatus=
        # (fwupd-refresh exits 2 for "nothing to do" and that is a success).
        ok = t.get("Result") == "success"
        last_ok = _epoch(t.get("ExecMainExitTimestamp")) if ok else None
        if last_ok is not None and now - last_ok <= TIMER_MISSES * interval:
            continue
        if last_ok is None and now - last <= TIMER_MISSES * interval and _epoch(
                t.get("ExecMainStartTimestamp")) is None:
            continue                      # first run still ahead / just fired
        hours = interval / 3600
        every = f"{hours:.0f} h" if hours >= 1 else f"{interval / 60:.0f} min"
        since = (f"last success {(now - last_ok) / 3600:.0f} h ago" if last_ok
                 else f"its last run ended {t.get('Result') or 'without success'}"
                      + (f" (exit status {t.get('ExecMainStatus')})"
                         if str(t.get("ExecMainStatus") or "0") != "0" else "")
                      if _epoch(t.get("ExecMainStartTimestamp")) else "it has never run")
        alerts.append(Alert(
            key=f"timer-unsucceeded:{svc}",
            severity="warning",
            title=f"{svc} has not succeeded in {TIMER_MISSES}x its interval ({every})",
            fix=_journal_cmd(svc, scope),
            detail=f"Its timer fires every ~{every}; {since}. It is not marked failed, so "
                   "nothing else shows it.",
            items=[f"{scope} timer {t.get('timer')}"],
        ))
    return alerts


# ---- timers that stopped firing ---------------------------------------------

#: A running timer whose own next elapse is this far in the past has stopped
#: firing even though systemd still calls it active (systemd fires an elapsed
#: timer at once, so a late one is never a matter of seconds).
TIMER_LATE_S = 15 * 60.0

#: Enabled states: the owner installed the timer to run. `disabled` is a
#: decision (that is how a job is retired) and claims nothing.
_ENABLED = ("enabled", "enabled-runtime", "linked", "linked-runtime")


def _stopped_timer_alerts(timers: list[dict], rules: list[dict], now: float) -> list[Alert]:
    """Timers meant to run that do not:

    * ENABLED but not active — stopped by hand, or `enable` without `--now`.
      Skipped: a timer whose start condition was false (ConditionResult=no
      after a check — systemd decided, on purpose), and a VENDOR timer
      (/usr, /lib) that never started this boot — a distro unit wanted by a
      target this host does not run (drkonqi under GNOME).
    * ACTIVE but its next elapse is TIMER_LATE_S in the past.

    Grouped like failed units: same scope + name prefix → one cause. okuro's
    core timer is `_unit_alerts`' (unit-down), never counted twice."""
    hits: dict[tuple, list[tuple[str, str]]] = {}
    for t in timers:
        timer, scope = str(t.get("timer") or ""), t.get("scope", USER)
        props = t.get("timer_props") or {}
        if not timer or timer in _CORE_SERVICES:
            continue
        if _ignored(timer, rules) or _ignored(str(t.get("service") or ""), rules):
            continue
        active = props.get("ActiveState", "")
        nxt = float(t.get("next") or 0)
        if active in ("active", "activating", "reloading"):
            if nxt and now - nxt > TIMER_LATE_S:
                why = f"active but {int((now - nxt) // 60)} min past its own scheduled time"
            else:
                continue
        elif active and props.get("UnitFileState") in _ENABLED:
            if props.get("ConditionResult") == "no" and _epoch(props.get("ConditionTimestamp")):
                continue
            ever_started = _epoch(props.get("InactiveExitTimestamp")) is not None
            vendor = str(props.get("FragmentPath") or "").startswith(("/usr/", "/lib/"))
            if vendor and not ever_started:
                continue
            why = (f"enabled but {active} — " +
                   ("it was stopped" if ever_started else "never started since boot"))
        else:
            continue
        stem = timer.rsplit(".", 1)[0]
        prefix = stem.rsplit("-", 1)[0] if "-" in stem else stem
        hits.setdefault((scope, prefix), []).append((timer, why))

    alerts: list[Alert] = []
    for (scope, prefix), items in sorted(hits.items()):
        names = sorted(n for n, _ in items)
        sc = "--user " if scope == USER else ""
        sudo = "sudo " if scope == SYSTEM else ""
        fix = (f"{sudo}systemctl {sc}start {' '.join(names)} — or, if it is retired: "
               f"{sudo}systemctl {sc}disable {' '.join(names)}")
        if len(names) == 1:
            alerts.append(Alert(
                key=f"timer-stopped:{names[0]}",
                severity="warning",
                title=f"{names[0]} is not firing" + ("" if scope == USER else " (system timer)"),
                fix=fix,
                detail=f"{items[0][1]}. Its job will not run until the timer does.",
            ))
            continue
        alerts.append(Alert(
            key=f"timer-stopped:{scope}:{prefix}-*",
            severity="warning",
            title=f"{len(names)} {prefix}-* timers are not firing",
            fix=fix,
            detail="Their jobs will not run until the timers do.",
            count=len(names),
            items=[f"{n}: {w}" for n, w in sorted(items)],
        ))
    return alerts


# ---------------------------------------------------------------------------
# Daemon tasks — hung or timing out
# ---------------------------------------------------------------------------

def _daemon_state() -> dict:
    """~/.okuro/daemon/state.yaml, written by the daemon scheduler (task-timeout
    work, 2026-10-05). Read as a FILE CONTRACT, not via the scheduler module:
    the web process must not import daemon internals. {} when absent."""
    import yaml

    from okuro.db.engine import okuro_home

    try:
        data = yaml.safe_load((okuro_home() / "daemon" / "state.yaml").read_text()) or {}
    except FileNotFoundError:
        return {}
    return data if isinstance(data, dict) else {}


def _parse_iso(value) -> Optional[float]:
    from datetime import datetime

    try:
        return datetime.fromisoformat(str(value)).timestamp()
    except (TypeError, ValueError):
        return None


#: Failures in a row before a task counts as failing — the threshold the
#: scheduler's author proposed (one transient failure is not a cause).
_FAILING_AFTER = 3

#: Skips in a row before a task counts as skipping (okuro.system.job_status):
#: one skip can be a passing gap, two mean the precondition stays missing.
SKIP_ALERT_AFTER = 2

#: A run still going after SLOW_FACTOR x its last good run's duration, and at
#: least SLOW_EXTRA_S beyond it, is running far past what it normally takes —
#: even when its timeout is hours away (full-suite: 3600 s, usually minutes).
SLOW_FACTOR = 3.0
SLOW_EXTRA_S = 600.0


def _usual_duration(runs: dict, tid: str) -> Optional[float]:
    """The last FINISHED run's duration when it ended ok. While a run is in
    flight, `runs[tid]` still holds the previous run (scheduler.py writes it
    only at the finish), so this is the honest "what it usually takes"."""
    prev = runs.get(tid) if isinstance(runs.get(tid), dict) else None
    if not prev or prev.get("status") != "ok":
        return None
    try:
        d = float(prev.get("duration_s"))
    except (TypeError, ValueError):
        return None
    return d if d > 0 else None


def _daemon_task_alerts(state: dict, now: float, daemon_up: bool) -> list[Alert]:
    """Schema (scheduler.py): running {id: {started_at, deadline}}, runs {id:
    {status ok|failed|timeout, duration_s, error, consecutive_failures,
    consecutive_timeouts}}.

    While the daemon unit is down its `running` entries are leftovers and every
    task is a symptom of that — the unit alert carries the cause.
    """
    if not daemon_up:
        return []
    alerts: list[Alert] = []
    running = state.get("running") if isinstance(state.get("running"), dict) else {}
    runs = state.get("runs") if isinstance(state.get("runs"), dict) else {}
    overdue, slow = [], []
    for tid, rec in sorted(running.items()):
        deadline = _parse_iso((rec or {}).get("deadline"))
        if deadline is not None and deadline < now:
            mins = int((now - deadline) // 60)
            overdue.append(f"{tid}: {mins} min past its deadline")
            continue
        started = _parse_iso((rec or {}).get("started_at"))
        usual = _usual_duration(runs, tid)
        if started is None or usual is None:
            continue
        elapsed = now - started
        if elapsed > max(SLOW_FACTOR * usual, usual + SLOW_EXTRA_S):
            slow.append(f"{tid}: running {int(elapsed // 60)} min, usually {usual:.0f} s")
    if slow:
        alerts.append(Alert(
            key="daemon-task-slow",
            severity="warning",
            title=f"{len(slow)} daemon task(s) running far longer than usual",
            fix="journalctl --user -u okuro-daemon -n 300 | grep -E 'executing|completed'",
            detail=(f"Each has run over {SLOW_FACTOR:.0f}x its last good run (and at least "
                    f"{SLOW_EXTRA_S / 60:.0f} min more); its timeout has not hit yet. "
                    "While it runs, its next runs are skipped."),
            count=len(slow),
            items=slow,
        ))
    if overdue:
        alerts.append(Alert(
            key="daemon-task-hung",
            severity="error",
            title=f"{len(overdue)} daemon task(s) running past their timeout",
            fix="systemctl --user restart okuro-daemon",
            detail="The daemon should have killed these runs at their deadline; "
                   "while they hang, their next runs are skipped.",
            count=len(overdue),
            items=overdue,
        ))
    timed_out, failing, skipping = [], [], []
    for tid, rec in sorted(runs.items()):
        rec = rec or {}
        if (rec.get("status") in ("skipped", "partial")
                and (rec.get("consecutive_skips") or 0) >= SKIP_ALERT_AFTER):
            # partial = some items failed (okuro.system.job_status.JobPartial);
            # same cause: the work is not getting done.
            why = str(rec.get("reason") or rec.get("error") or "")[:160]
            verb = "incomplete" if rec.get("status") == "partial" else "skipped"
            skipping.append(f"{tid}: {verb} {rec['consecutive_skips']}x in a row"
                            + (f" — {why}" if why else ""))
        elif rec.get("status") == "timeout":
            n = rec.get("consecutive_timeouts") or 1
            timed_out.append(f"{tid}: timed out ({n}x in a row)")
        elif rec.get("status") == "failed" and (rec.get("consecutive_failures") or 0) >= _FAILING_AFTER:
            err = str(rec.get("error") or "")[:160]
            failing.append(f"{tid}: failed {rec['consecutive_failures']}x in a row"
                           + (f" — {err}" if err else ""))
    if timed_out:
        alerts.append(Alert(
            key="daemon-task-timeout",
            severity="warning",
            title=f"{len(timed_out)} daemon task(s) killed for overrunning their timeout",
            fix="journalctl --user -u okuro-daemon -n 300 | grep 'TIMED OUT'",
            detail="Their last run was stopped at its deadline. Work it committed before "
                   "the kill was kept (cortex commits file by file, for one); what it had "
                   "not reached is picked up by the next run.",
            count=len(timed_out),
            items=timed_out,
        ))
    if skipping:
        alerts.append(Alert(
            key="daemon-task-skipping",
            severity="warning",
            title=f"{len(skipping)} daemon task(s) skipping their work {SKIP_ALERT_AFTER}+ times in a row",
            fix="journalctl --user -u okuro-daemon -n 300 | grep SKIPPED",
            detail="Each ran and did not do its work: a precondition was missing, or some "
                   "of its items failed (named below). Not a failure, so nothing else "
                   "shows it — fix the cause.",
            count=len(skipping),
            items=skipping,
        ))
    if failing:
        alerts.append(Alert(
            key="daemon-task-failing",
            severity="warning",
            title=f"{len(failing)} daemon task(s) failing {_FAILING_AFTER}+ times in a row",
            fix="journalctl --user -u okuro-daemon -n 300 | grep -i 'handler raised'",
            count=len(failing),
            items=failing,
        ))
    return alerts


# ---------------------------------------------------------------------------
# Aggregation
# ---------------------------------------------------------------------------

def _detector_failed(name: str, exc: BaseException) -> Alert:
    return Alert(
        key=f"detector:{name}",
        severity="warning",
        title=f"okuro could not check {name}",
        fix="Check the orchestrator log: journalctl --user -u okuro-orchestrator -n 50",
        detail=f"{type(exc).__name__}: {str(exc)[:200]}",
    )


def collect_alerts(secrets: Optional[dict] = None) -> list[dict]:
    """Every current cause, worst first. [] means okuro is healthy.

    `secrets` is the caller's `secrets_status()` (the orchestrator adds its own
    "no API token" knowledge to it); read here when not given.
    """
    alerts: list[Alert] = []

    if secrets is None:
        try:
            from okuro.keyring.storage import secrets_status

            secrets = secrets_status()
        except Exception as exc:  # noqa: BLE001
            secrets = {}
            alerts.append(_detector_failed("the keyring", exc))
    locked = bool(secrets.get("locked"))

    repo_symptoms = 0
    try:
        repo, repo_symptoms = _repo_alerts(_repo_rows(), keyring_locked=locked)
        alerts += repo
    except Exception as exc:  # noqa: BLE001
        alerts.append(_detector_failed("managed repos", exc))

    alerts += _keyring_alert(secrets, repo_symptoms)

    try:
        from okuro.system.code_version import checkout_root
        from okuro.system.mcp_servers import find_mcp_servers

        root = checkout_root()
        servers = find_mcp_servers()
        newest = _newest_source_mtime(root) if root and servers else 0.0
        alerts += _mcp_server_alerts(servers, newest)
    except Exception as exc:  # noqa: BLE001
        alerts.append(_detector_failed("agent MCP servers", exc))

    units: dict[str, str] = {}
    try:
        units = _unit_states()
        alerts += _unit_alerts(units)
    except Exception as exc:  # noqa: BLE001
        alerts.append(_detector_failed("systemd units", exc))

    try:
        rules = _ignore_rules()
        snap = _systemd_snapshot()
        alerts += _ignore_rule_alerts(rules)
        alerts += _failed_unit_alerts(snap["failed"], rules)
        alerts += _timer_alerts(snap["timers"], {u["unit"] for u in snap["failed"]}, rules,
                                time.time())
        alerts += _stopped_timer_alerts(snap["timers"], rules, time.time())
    except Exception as exc:  # noqa: BLE001
        alerts.append(_detector_failed("failed units and timers", exc))

    try:
        # Unknown unit state (no systemd) counts as up: never hide on a guess.
        daemon_up = units.get("okuro-daemon.service", "active") in ("active", "reloading")
        alerts += _daemon_task_alerts(_daemon_state(), time.time(), daemon_up)
    except Exception as exc:  # noqa: BLE001
        alerts.append(_detector_failed("daemon tasks", exc))

    for extra in EXTRA_DETECTORS:
        try:
            alerts += extra()
        except Exception as exc:  # noqa: BLE001
            alerts.append(_detector_failed(getattr(extra, "__name__", "a detector"), exc))

    alerts.sort(key=lambda a: (SEVERITY_ORDER.get(a.severity, len(SEVERITY_ORDER)), a.key))
    return [asdict(a) for a in alerts]


def _bridge_alerts() -> list[Alert]:
    """Model calls on a fallback instead of their preferred provider; paid-call budget."""
    from okuro.bridge.tracker import health_alerts

    return health_alerts()


def _cortex_purpose_alerts() -> list[Alert]:
    """A file's purpose regenerated again and again — the enrich loop's signature."""
    from okuro.cortex.purpose import churn_alerts

    return churn_alerts()


def _abandoned_worktree_alerts() -> list[Alert]:
    """Never-committed worktrees idle for days. `okuro wt prune` keeps them
    forever (it cannot tell "not started" from "abandoned"), so they are made
    visible here and removed on purpose — never by a sweep."""
    from okuro.repos.worktree_prune import ABANDONED_AFTER_DAYS, abandoned

    from okuro.system.serving import source_checkout

    repo = source_checkout()
    if not (repo / ".git").exists():
        return []
    trees = abandoned(repo)
    if not trees:
        return []
    n = len(trees)
    return [Alert(
        key="worktree-abandoned",
        severity="warning",
        title=(f"{n} worktree{'s' if n != 1 else ''} never committed, idle more than "
               f"{ABANDONED_AFTER_DAYS} days"),
        fix=("Look inside each; keep what matters by committing it. Then remove: "
             "git -C " + str(repo) + " worktree remove [--force] <path> && "
             "git -C " + str(repo) + " branch -d <branch>"),
        detail="okuro wt prune never removes a tree without commits of its own.",
        count=n,
        items=[f"{t['path']} ({t['branch']}) — idle {t['idle_days']} d, "
               f"{t['uncommitted']} uncommitted" + (", locked" if t["locked"] else "")
               for t in trees],
    )]


def _main_red_alerts() -> list[Alert]:
    """One alert per id the watch after merge confirmed red on main.

    Read from the stored main-failure list (okuro.system.main_watch); clears
    itself when the id passes again or the owner marks it known.
    """
    from okuro.system.main_watch import open_alerts, store_path

    out: list[Alert] = []
    for a in open_alerts():
        if not a.get("id"):
            return [Alert(key="main-red:store", severity="warning",
                          title="the stored main-failure list cannot be read",
                          fix=f"Inspect {store_path()} (it must be JSON)")]
        sha = str(a.get("sha") or "")[:9]
        since = str(a.get("range_from") or "")[:9]
        out.append(Alert(
            key=f"main-red:{a['id']}",
            severity="error",
            title=f"main is red: {a['id']}",
            fix=("Fix it — the todo names the commits since the last green run. Or accept "
                 f"it: scripts/full_suite_gate.py --mark-known '{a['id']}' --reason '<why>'"),
            detail=(f"red at {sha}" + (f", green at {since}" if since else "")
                    + f" — {a.get('first_line') or 'no failing line captured'}"),
            items=list(a.get("commits") or []),
        ))
    return out


def _agy_hook_alerts() -> list[Alert]:
    """Antigravity tool calls refused by a pre-tool hook that gives no reason."""
    from okuro.sense.providers.antigravity import hook_deny_alerts

    return hook_deny_alerts()


def _cold_read_alerts() -> list[Alert]:
    """Model bytes a loader reads from the RAID (the daily sweep's report)."""
    from okuro.ai_models.cold_reads import health_alerts

    return health_alerts()


#: Further detectors, each `() -> list[Alert]`. A detector that belongs to a
#: subsystem (e.g. the daemon's own task watchdog) lives in that subsystem and
#: is listed here through a lazy import, so this file never reaches into its
#: internals and a subsystem that fails to import costs one detector alert.
EXTRA_DETECTORS: list[Callable[[], list[Alert]]] = [_bridge_alerts, _cortex_purpose_alerts,
                                                    _abandoned_worktree_alerts,
                                                    _main_red_alerts, _agy_hook_alerts,
                                                    _cold_read_alerts]
