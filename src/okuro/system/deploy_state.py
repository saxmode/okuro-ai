# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The auto-deploy's outcome as data: what the last deploy did, whether
#          the live UI matches the frontend sources, and the owner alert when
#          it does not (one Inbox signal + ONE owner-notice item for the
#          problem, closed by the next deploy that puts the UI live).
# index:
#   STATE_FILE / def state_path / def read_state / def write_state
#   def first_error            (the first compiler/bundler error in a build log)
#   def ui_status              (is the live UI at the frontend sources? for doctor/agents)
#   ITEM_KEY / def _push        (the owner-notice item: open on a failed deploy, close on a live one)
#   class Alerts               (injectable: signal file/resolve + push; tests pass fakes)
#   def alert                  (file or resolve, from a recorded state)
#   def record                 (the hook's entry: state + alert, returns the reason line)
#   def main                   (CLI: record | status | first-error)
# AGENT_HEADER_END -->
"""Deploy state — so "deploy … done" can no longer stand for "the UI shipped".

WHY. ``scripts/git-hooks/okuro-deploy`` logged "frontend build FAILED
(non-fatal)" and then, unconditionally, "deploy <sha> done" — 98 times in
``~/.okuro/logs/auto-deploy.log`` by 2026-10-05. Merging sessions read the
last line, the owner opened the app and saw the old UI (memories 9bd1d19f,
df64fd48, 9034c472, 87c7bc65). The class is "a terminal status line that does
not aggregate its steps": the hook now collects every step's failure and
writes "done" only when none failed, and this module turns the outcome into
something a tool can read and a person is told about.

Runs two ways:

* as a FILE, from the hook: ``python deploy_state.py record …``. Stdlib only at
  import time, so the hook works with a bare ``python3`` (fresh clone, test
  tree). The alert imports okuro lazily and is skipped, logged, when okuro is
  not importable.
* as a MODULE: ``okuro.system.doctor`` reads :func:`ui_status`.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

if __name__ == "__main__":
    # Run as a file, sys.path[0] is this directory — whose module names
    # (docker, security, storage, …) would shadow real packages for the lazy
    # okuro imports below. Drop it; okuro resolves from the interpreter.
    _here = Path(__file__).resolve().parent
    sys.path[:] = [p for p in sys.path if p and Path(p).resolve() != _here]

STATE_FILE = "deploy.json"
SCHEMA = 1

#: Frontend outcomes. ``live`` and ``unchanged`` mean the UI matches the
#: sources; every other value means it does not.
FRONTEND_OK = ("live", "unchanged")
FRONTEND_BAD = ("failed", "swap_failed", "not_swapped", "stale_no_builder")

SIGNAL_REF = "deploy:frontend"
FIX_HINT = ("Run `npm --prefix src/okuro/web/frontend run build` in the okuro repo, fix the "
            "first error, and commit — the next deploy puts the UI live.")
#: The owner's version of FIX_HINT: where in okuro to act. The command above
#: stays on the Inbox signal, for the agent that fixes it.
OWNER_ACTION = ("Ask an agent to fix the screen's build: the deploy signal in okuro's Inbox "
                "has the first error.")


# ── state file ───────────────────────────────────────────────────────────────

def _home() -> Path:
    env = os.environ.get("OKURO_HOME")
    return Path(env) if env else Path.home() / ".okuro"


def state_path() -> Path:
    return _home() / "state" / STATE_FILE


def read_state(path: Optional[Path] = None) -> Optional[dict]:
    p = path or state_path()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_state(state: dict, path: Optional[Path] = None) -> Path:
    """Atomic: a reader never sees half a file."""
    p = path or state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, p)
    return p


# ── build log → first error ──────────────────────────────────────────────────

_TS = re.compile(r"error TS\d+:")
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_GENERIC = re.compile(r"(^|[\s\[])(error|ERR_[A-Z_]+|Error:)", re.I)
_NOT_ERROR = re.compile(r"\b0 errors?\b|errorOverlay|error-toast", re.I)


def first_error(text: str, limit: int = 300) -> str:
    """The first compiler error in a build log, one line.

    Order: a TypeScript diagnostic (``tsc -b`` is the gate that failed every
    recorded time); vite's "error during build:" with the line after it; any
    other line that says error; the last non-empty line."""
    lines = [_ANSI.sub("", ln).rstrip() for ln in (text or "").splitlines()]
    lines = [ln for ln in lines if ln.strip()]
    pick = ""
    for ln in lines:
        if _TS.search(ln):
            pick = ln
            break
    if not pick:
        for i, ln in enumerate(lines):
            if "error during build" in ln:
                pick = " ".join(x.strip() for x in lines[i:i + 2])
                break
    if not pick:
        for ln in lines:
            if _GENERIC.search(ln) and not _NOT_ERROR.search(ln):
                pick = ln
                break
    if not pick and lines:
        pick = lines[-1]
    pick = pick.strip()
    return pick if len(pick) <= limit else pick[: limit - 1] + "…"


# ── is the live UI at the sources? ───────────────────────────────────────────

def _newer_than(root: Path, mark: float) -> Optional[str]:
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != "node_modules"]
        for f in filenames:
            p = Path(dirpath) / f
            try:
                if p.stat().st_mtime > mark:
                    return str(p)
            except OSError:
                continue
    return None


def ui_status(web: Optional[Path] = None, state: Optional[dict] = None) -> dict:
    """``{live_ui, ui_current, newer_source, last_deploy}`` for doctor and agents.

    ``ui_current`` is the hook's own staleness rule (a frontend source newer
    than the live index.html means the UI is behind), so this answers "is the
    live UI at HEAD?" without trusting any log line. ``last_deploy`` is the
    recorded state, or None before the first recorded deploy."""
    if web is None:
        web = Path(__file__).resolve().parents[1] / "web"
    dist, fe = web / "dist", web / "frontend"
    index = dist / "index.html"
    try:
        live = (dist / ".commit-sha").read_text(encoding="utf-8").strip() or None
    except OSError:
        live = None
    newer = None
    if index.is_file():
        mark = index.stat().st_mtime
        newer = _newer_than(fe / "src", mark) if (fe / "src").is_dir() else None
        if not newer and (fe / "package.json").is_file() and (fe / "package.json").stat().st_mtime > mark:
            newer = str(fe / "package.json")
    elif fe.is_dir():
        newer = "(no built dist)"
    return {"live_ui": live, "ui_current": newer is None, "newer_source": newer,
            "last_deploy": read_state() if state is None else state}


# ── alert ────────────────────────────────────────────────────────────────────

def _signal_file(state: dict) -> str:
    """One OPEN Inbox signal for the condition "the UI is not live", refreshed
    by each failed deploy (the failed shas accumulate in its evidence)."""
    from okuro.db import get_db
    from okuro.sense.signals import signal_add

    db = get_db()
    summary = (f"okuro UI not live — deploy {state['sha']}: {_what(state)}; "
               f"UI still {_short(state.get('live_ui'))}")
    row = db.fetchone("SELECT id, evidence FROM signals WHERE status = 'open' AND source_ref = ?",
                      (SIGNAL_REF,))
    evidence = {"scanner": "deploy", "project": "okuro", "sha": state["sha"],
                "live_ui": state.get("live_ui"), "first_error": state.get("first_error"),
                "build_log": state.get("build_log"), "failures": state.get("failures", [])}
    if row:
        try:
            old = json.loads(row["evidence"] or "{}")
        except (TypeError, ValueError):
            old = {}
        evidence["failed_deploys"] = list(dict.fromkeys(
            (old.get("failed_deploys") or []) + [state["sha"]]))[-20:]
        db.execute("UPDATE signals SET summary = ?, evidence = ?, suggested_action = ? WHERE id = ?",
                   (summary, json.dumps(evidence), FIX_HINT, row["id"]))
        return str(row["id"])
    evidence["failed_deploys"] = [state["sha"]]
    return signal_add(source="sysmon", severity="crit", summary=summary, source_ref=SIGNAL_REF,
                      evidence=evidence, suggested_action=FIX_HINT)["id"]


def _signal_resolve(state: dict) -> int:
    from okuro.db import get_db

    cur = get_db().execute(
        "UPDATE signals SET status = 'expired', discard_reason = ? "
        "WHERE status = 'open' AND source_ref = ?",
        (f"resolved: deploy {state['sha']} put the UI live", SIGNAL_REF))
    return int(getattr(cur, "rowcount", 0) or 0)


#: ONE owner-notice item for "the screen did not update", whichever deploy
#: failed: a second failed deploy updates it (no second push), the next deploy
#: that puts the UI live closes it — like the Inbox signal it sits beside.
ITEM_KEY = "deploy:frontend"


def _push(state: dict, resolved: bool) -> list:
    from okuro.notify import WARNING, Notice
    from okuro.notify.owner import notify_owner, resolve
    from okuro.notify.templates import INBOX_SIGNALS

    if resolved:
        closed = resolve(ITEM_KEY)
        return [{"channel": "queue", "status": "sent" if closed else "refused",
                 "error": None if closed else "no open item"}]
    n = Notice(headline="The okuro screen did not update: the new version failed to build",
               action=OWNER_ACTION, severity=WARNING, source="okuro-deploy",
               link=INBOX_SIGNALS, dedupe_key=ITEM_KEY,
               details=(f"Deploy {state['sha']}: {_what(state)}. The screen still shows "
                        f"version {_short(state.get('live_ui'))}; the server part did "
                        f"restart on the new code.\nFirst error: "
                        f"{state.get('first_error') or 'not captured'}\n"
                        f"Build output: {state.get('build_log') or 'auto-deploy.log'}"))
    return notify_owner(n)["rows"]


@dataclass
class Alerts:
    """Where the alert goes. Defaults are okuro's Inbox signal and the owner-notice
    item (okuro.notify.owner); tests pass fakes."""

    file_signal: Callable[[dict], str] = _signal_file
    resolve_signals: Callable[[dict], int] = _signal_resolve
    push: Callable[[dict, bool], list] = _push


def _short(sha: Optional[str]) -> str:
    return (sha or "unknown")[:9]


def _what(state: dict) -> str:
    return {"failed": "frontend build FAILED",
            "swap_failed": "frontend swap FAILED",
            "not_swapped": "frontend NOT swapped (orchestrator kept running)",
            "stale_no_builder": "frontend STALE, build script missing"}.get(
                state.get("frontend", ""), "frontend not live")


def alert(state: dict, alerts: Optional[Alerts] = None) -> str:
    """File (frontend not live) or resolve (frontend live/unchanged). Returns
    one log line. Never raises: a broken alert must not hide the deploy line."""
    if os.environ.get("OKURO_DEPLOY_ALERTS", "").lower() == "off":
        return "alert skipped (OKURO_DEPLOY_ALERTS=off)"
    a = alerts or Alerts()
    fe = state.get("frontend")
    try:
        if fe in FRONTEND_BAD:
            sid = a.file_signal(state)
            rows = a.push(state, False) or []
            sent = ", ".join(f"{r.get('channel')} {r.get('status')}" for r in rows) or "no push"
            return f"alert: Inbox signal {str(sid)[:8]} open, {sent}"
        if fe in FRONTEND_OK:
            n = a.resolve_signals(state)
            if n:
                rows = a.push(state, True) or []
                sent = ", ".join(f"{r.get('channel')} {r.get('status')}" for r in rows) or "no push"
                return f"alert: resolved {n} open UI-not-live signal(s), {sent}"
            return ""
        return ""
    except ImportError as exc:
        return f"alert NOT filed — okuro not importable here ({exc})"
    except Exception as exc:  # noqa: BLE001
        return f"alert FAILED — {type(exc).__name__}: {exc}"


# ── the hook's entry ─────────────────────────────────────────────────────────

def record(*, sha: str, trigger: str, status: str, frontend: str, failures: list[str],
           live_ui: Optional[str], build_log: Optional[str] = None,
           alerts: Optional[Alerts] = None, path: Optional[Path] = None) -> tuple[dict, str]:
    """Write the state and alert. Returns ``(state, alert log line)``."""
    err = ""
    if build_log and frontend == "failed":
        try:
            err = first_error(Path(build_log).read_text(encoding="utf-8", errors="replace"))
        except OSError:
            err = ""
    prev = read_state(path) or {}
    now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    state = {
        "schema": SCHEMA, "sha": sha, "trigger": trigger, "finished_at": now,
        "status": status, "frontend": frontend, "failures": list(failures),
        "live_ui": live_ui, "ui_matches_sources": frontend in FRONTEND_OK,
        "first_error": err or None,
        "build_log": build_log if frontend == "failed" else None,
        "last_done": ({"sha": sha, "finished_at": now} if status == "done"
                      else prev.get("last_done")),
    }
    write_state(state, path)
    return state, alert(state, alerts)


def main(argv: Optional[list[str]] = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="deploy_state")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record", help="write the deploy state and alert (the hook calls this)")
    r.add_argument("--sha", required=True)
    r.add_argument("--trigger", default="unknown")
    r.add_argument("--status", choices=("done", "partial"), required=True)
    r.add_argument("--frontend", choices=FRONTEND_OK + FRONTEND_BAD, required=True)
    r.add_argument("--failure", action="append", default=[])
    r.add_argument("--live-ui", default="")
    r.add_argument("--build-log", default="")
    r.add_argument("--log", default="", help="append the alert line here")
    s = sub.add_parser("status", help="print the live-UI status as JSON")
    s.add_argument("--web", default="")
    f = sub.add_parser("first-error", help="print the first error in a build log")
    f.add_argument("log")
    args = ap.parse_args(argv)

    if args.cmd == "first-error":
        print(first_error(Path(args.log).read_text(encoding="utf-8", errors="replace")))
        return 0
    if args.cmd == "status":
        print(json.dumps(ui_status(Path(args.web) if args.web else None), indent=2))
        return 0
    state, line = record(sha=args.sha, trigger=args.trigger, status=args.status,
                         frontend=args.frontend, failures=args.failure,
                         live_ui=args.live_ui or None, build_log=args.build_log or None)
    if line and args.log:
        with open(args.log, "a", encoding="utf-8") as fh:
            fh.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}]   {line}\n")
    # stdout = the reason line for the hook's PARTIAL verdict (empty when none)
    if state.get("first_error"):
        print(state["first_error"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
