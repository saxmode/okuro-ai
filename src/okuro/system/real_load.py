# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Disaster guard P1 — a change on a scheduler / runtime / GPU-lease path
#          is "done" only after a REAL-LOAD run under a lease passed on the live
#          machine (measured, never simulated); until then no further change on
#          that path class merges. One definition of the path class, read by the
#          merge gate (scripts/git-hooks/okuro-merge-gates) and the brief contract.
# index: REAL_LOAD_PATHS / constants | def in_class / def touches / def named_in |
#        ledger (def ledger_path, def accepted, def record) | git helpers |
#        def pending | def deployed_at | readers (make / leases / guard) |
#        def evaluate | def gate | def accept | CLI (gate / accept / status)
# AGENT_HEADER_END -->
"""Real-load acceptance before "done" (owner "all rec" 2026-11-28, memory 32b641d6;
report 899b2917 proposal P1, the guard ranked first).

WHAT HAPPENED. 16-17 Nov: the GPU core was rebuilt step by step. Every step
passed review — against its own spec, in simulation: 21 of 28 briefs FORBADE a
GPU lease or a live call, 0 of 28 asked for a real-load run. The first stall
under the owner's ordinary jobs came 2 h 36 min after step 2a went live, five of
one class within the hour, and six more merges landed on top of it.

THE RULE. Code goes live on MERGE here (post-merge deploys it), so a change
cannot be load-tested on this machine before it merges. What can be enforced is
that nothing STACKS on an unproven change: once a merge changes a path in
:data:`REAL_LOAD_PATHS`, it is PENDING until a real-load run after its deploy
passes; while it is pending, the merge gate refuses the next merge that changes
the class. A run passes on measured facts only (:func:`evaluate`, every check
must hold — unknown never passes):

* ``REAL_LOAD_JOBS`` Make jobs finished ``done`` back to back after the deploy,
  each on a GPU card (``ran_on``), none failed among them;
* at least one GPU lease in the ledger overlaps that run;
* the GPU guard sampled the cards BUSY (util % > 0) during it;
* the guard recorded no breach during it.

The gate evaluates the pending change itself at merge time, so the owner's own
jobs accept it with no extra step. ``python -m okuro.system.real_load accept``
prints the same evidence and records it. The owner may waive one pending change
with his words: ``OKURO_REAL_LOAD_WAIVER='"<his words>" — <where/when>'``.

GRANDFATHERED. Only changes merged after this gate reached the branch count —
the first-parent commit that brought this file in is the line.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from calendar import timegm
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

#: The scheduler / runtime / GPU-lease path class. Measured, not guessed: the
#: 16-17 Nov rebuild changed 21 backend files under inference/ plus the Make
#: queue and its runner; the rest are the lease holders outside inference/
#: (tests/system/test_real_load.py fails on a lease holder missing here).
REAL_LOAD_PATHS: tuple[str, ...] = (
    "src/okuro/inference/",                 # GPU owner: broker + leases, runtimes, engines, serving, ComfyUI
    "src/okuro/media/make.py",              # the Make queue: admits and orders GPU work
    "src/okuro/media/make_running.py",
    "src/okuro/media/module_runner.py",     # runs one Make item on a runtime
    "src/okuro/jobs/runner.py",             # durable jobs; GPU kinds run under `okuro gpu run`
    "src/okuro/jobs/kinds.py",
    "src/okuro/cli/cmd_gpu.py",             # `okuro gpu run`: any command under a lease
    "src/okuro/voice/stt_gpu.py",           # lease holders outside inference/
    "src/okuro/peer/delivery/tts_moss.py",
    "src/okuro/peer/delivery/tts_qwen.py",
    "src/okuro/system/nvml.py",             # the GPU truth admission and the guard read
)
#: How many Make jobs make a real-load run, back to back.
REAL_LOAD_JOBS = 3
#: "Back to back": the next job started at most this long after the previous ended.
BACK_TO_BACK_GAP_S = 300.0
#: The env var that carries the owner's waiver for one pending change.
WAIVER_ENV = "OKURO_REAL_LOAD_WAIVER"
SELF = "src/okuro/system/real_load.py"
REFUSED = 3          # gate exit code: refused (anything else non-zero = did not run)

_DEPLOY_LINE = re.compile(r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\] deploy ([0-9a-f]{7,40}) (done|PARTIAL)\b")


# ── the path class ───────────────────────────────────────────────────────────

def in_class(path: str) -> bool:
    p = path.strip().lstrip("./")
    return any(p.startswith(c) if c.endswith("/") else p == c for c in REAL_LOAD_PATHS)


def touches(paths: Iterable[str]) -> list[str]:
    """The paths of ``paths`` in the real-load class, in order."""
    return [p for p in paths if in_class(p)]


def named_in(text: str) -> list[str]:
    """Class paths a brief NAMES (``inference/broker.py``, ``src/okuro/media/make.py`` …)."""
    found: list[str] = []
    for entry in REAL_LOAD_PATHS:
        needle = entry[len("src/okuro/"):]
        rx = re.compile(r"(?<![\w-])(?:src/)?(?:okuro/)?" + re.escape(needle) + (r"[\w/.-]*" if needle.endswith("/") else r"(?![\w.])"))
        for m in rx.finditer(text or ""):
            tok = m.group(0).rstrip(".,;:)")
            if tok not in found:
                found.append(tok)
    return found


# ── the acceptance ledger ────────────────────────────────────────────────────

def ledger_path() -> Path:
    from okuro.db.engine import okuro_home

    return okuro_home() / "gates" / "real-load.json"


def _ledger() -> list[dict]:
    try:
        data = json.loads(ledger_path().read_text())
    except (OSError, ValueError):
        return []
    return [r for r in data if isinstance(r, dict) and r.get("sha")] if isinstance(data, list) else []


def record(entry: dict) -> None:
    rows = _ledger() + [entry]
    path = ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(rows[-200:], indent=1))
    os.replace(tmp, path)


# ── git ──────────────────────────────────────────────────────────────────────

def _git(repo: str, *args: str) -> tuple[int, str]:
    r = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, timeout=60)
    return r.returncode, r.stdout.strip()


def _is_ancestor(repo: str, a: str, b: str) -> bool:
    return _git(repo, "merge-base", "--is-ancestor", a, b)[0] == 0


def changed(repo: str, base: str, tree: str) -> list[str]:
    rc, out = _git(repo, "diff", "--name-only", base, tree)
    return out.splitlines() if rc == 0 else []


def accepted(repo: str, sha: str) -> Optional[dict]:
    """The ledger row that accepts ``sha``: for it, or for a commit that contains it."""
    for row in reversed(_ledger()):
        if row["sha"] == sha or _is_ancestor(repo, sha, row["sha"]):
            return row
    return None


def pending(repo: str, base: str) -> Optional[dict]:
    """The newest class change on ``base``'s first-parent line since the gate came in,
    unless a real-load run already accepted it. None when nothing is pending."""
    rc, line = _git(repo, "rev-list", "--first-parent", "--reverse", base, "--", SELF)
    gate_at = line.splitlines()[0] if rc == 0 and line else ""
    if not gate_at:
        return None                                   # the gate is not on base yet
    rc, out = _git(repo, "rev-list", "--first-parent", base, "--", *REAL_LOAD_PATHS)
    for sha in (out.splitlines() if rc == 0 else []):
        if sha != gate_at and not _is_ancestor(repo, gate_at, sha):
            return None                               # older than the gate: grandfathered
        if accepted(repo, sha):
            return None
        _, subject = _git(repo, "log", "-1", "--format=%s", sha)
        _, when = _git(repo, "log", "-1", "--format=%cI", sha)
        _, files = _git(repo, "diff", "--name-only", f"{sha}^1", sha)
        return {"sha": sha, "subject": subject, "merged_at": when,
                "paths": touches(files.splitlines())}
    return None


# ── what the live machine recorded ───────────────────────────────────────────

def _epoch(value: Any) -> Optional[float]:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        pass
    try:
        return float(timegm(time.strptime(str(value)[:19], "%Y-%m-%dT%H:%M:%S")))
    except ValueError:
        return None


def deployed_at(repo: str, sha: str, log: Optional[Path] = None) -> Optional[float]:
    """When the first deploy that contains ``sha`` finished (auto-deploy.log verdict line)."""
    log = log or Path(os.path.expanduser("~/.okuro/logs/auto-deploy.log"))
    _, when = _git(repo, "log", "-1", "--format=%ct", sha)
    since = float(when) - 120 if when.isdigit() else 0.0
    try:
        with open(log, encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                if "] deploy " not in raw:
                    continue
                m = _DEPLOY_LINE.match(raw)
                if not m:
                    continue
                at = time.mktime(time.strptime(m.group(1), "%Y-%m-%d %H:%M:%S"))   # the log is local time
                if at >= since and _is_ancestor(repo, sha, m.group(2)):
                    return at
    except OSError:
        return None
    return None


def _make_rows(since: float) -> list[dict]:
    from okuro.web.gpu_past import _make_rows as rows

    return rows(since)


def _lease_rows(since: float, until: float) -> list[dict]:
    from okuro.web.gpu_page import _db_path
    from okuro.web.gpu_past import _lease_rows as rows

    return rows(_db_path(), since, until)


def _guard(sql: str, args: tuple) -> list[sqlite3.Row]:
    from okuro.inference.gpu_guard import guard_db_path

    path = guard_db_path()
    if not path.exists():
        return []
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    try:
        return con.execute(sql, args).fetchall()
    finally:
        con.close()


def _busy_max(since: float, until: float) -> Optional[float]:
    rows = _guard("SELECT MAX(util_pct) AS m FROM samples WHERE at BETWEEN ? AND ?", (since, until))
    return float(rows[0]["m"]) if rows and rows[0]["m"] is not None else None


def _breaches(since: float, until: float) -> int:
    rows = _guard("SELECT COUNT(*) AS n FROM records WHERE severity = 'breach' "
                  "AND COALESCE(first_at, at) BETWEEN ? AND ?", (since, until))
    return int(rows[0]["n"]) if rows else 0


READERS: dict[str, Callable[..., Any]] = {
    "deployed_at": deployed_at, "make_rows": _make_rows, "lease_rows": _lease_rows,
    "busy_max": _busy_max, "breaches": _breaches,
}


def _run_of(jobs: list[dict]) -> tuple[list[dict], list[str]]:
    """The first REAL_LOAD_JOBS done GPU jobs back to back; (run, why it is short)."""
    run: list[dict] = []
    for j in jobs:
        start, end = j["_start"], j["_end"]
        broken = (j.get("state") != "done" or not j.get("ran_on") or end is None
                  or (run and start - max(r["_end"] for r in run) > BACK_TO_BACK_GAP_S))
        if broken:
            run = []
            if j.get("state") == "done" and j.get("ran_on") and end is not None:
                run = [j]
            continue
        run.append(j)
        if len(run) >= REAL_LOAD_JOBS:
            return run, []
    return run, [f"{len(run)} of {REAL_LOAD_JOBS} Make jobs done back to back on a GPU card since the deploy"]


def evaluate(repo: str, sha: str, *, readers: Optional[dict] = None) -> dict:
    """The measured verdict for ``sha``: {ok, why[], evidence}. Every check must hold."""
    rd = {**READERS, **(readers or {})}
    live = rd["deployed_at"](repo, sha)
    if live is None:
        return {"ok": False, "sha": sha, "why": ["no finished deploy contains it yet"], "evidence": {}}
    jobs = []
    for j in rd["make_rows"](live):
        start, end = _epoch(j.get("started_at")), _epoch(j.get("finished_at"))
        if start is not None and start >= live:
            jobs.append({**j, "_start": start, "_end": end})
    jobs.sort(key=lambda j: j["_start"])
    run, why = _run_of(jobs)
    ev: dict = {"deployed_at": live, "jobs": [j.get("id") for j in run]}
    if not why:
        since, until = run[0]["_start"], max(j["_end"] for j in run)
        ev["window"] = [since, until]
        leases = rd["lease_rows"](since, until)
        busy = rd["busy_max"](since, until)
        breaches = rd["breaches"](since, until)
        ev.update(leases=len(leases), busy_pct_max=busy, breaches=breaches)
        if not leases:
            why.append("no GPU lease overlaps the run")
        if busy is None or busy <= 0:
            why.append("the GPU guard never sampled a card busy during the run")
        if breaches:
            why.append(f"the GPU guard recorded {breaches} breach(es) during the run")
    return {"ok": not why, "sha": sha, "why": why, "evidence": ev}


# ── the gate and the acceptance ──────────────────────────────────────────────

def gate(repo: str, base: str, tree: str, *, readers: Optional[dict] = None, out=None) -> int:
    """0 pass, REFUSED when this merge changes the class on top of a pending change."""
    out = out or sys.stderr
    mine = touches(changed(repo, base, tree))
    if not mine:
        return 0
    p = pending(repo, base)
    if p is None:
        return 0
    verdict = evaluate(repo, p["sha"], readers=readers)
    if verdict["ok"]:
        record({"sha": p["sha"], "at": time.time(), "by": "measured (merge gate)",
                "evidence": verdict["evidence"]})
        print(f"okuro: real-load acceptance — {p['sha'][:9]} passed under real load; recorded", file=out)
        return 0
    waiver = (os.environ.get(WAIVER_ENV) or "").strip()
    if waiver:
        record({"sha": p["sha"], "at": time.time(), "by": "owner waiver", "owner_quote": waiver})
        print(f"okuro: REAL-LOAD ACCEPTANCE WAIVED for {p['sha'][:9]} ({WAIVER_ENV}): {waiver}", file=out)
        return 0
    py = sys.executable
    print("\n".join([
        "",
        f"okuro: MERGE REFUSED — this merge changes {len(mine)} scheduler/runtime/GPU-lease file(s): "
        + ", ".join(mine[:5]) + (" …" if len(mine) > 5 else ""),
        f"  The last such change on main, {p['sha'][:9]} ({p['subject'][:70]}, merged {p['merged_at']}),",
        "  has not passed a real-load run yet: " + "; ".join(verdict["why"]) + ".",
        f"  Done is measured, never simulated: run {REAL_LOAD_JOBS} Make jobs back to back on the live machine",
        f"  (each on a GPU card, under a lease), then:  {py} -m okuro.system.real_load accept",
        "  Owner waiver, his words only:  "
        f"{WAIVER_ENV}='\"<his words>\" — <where/when>' git merge ...",
        "",
    ]), file=out)
    return REFUSED


def accept(repo: str, *, base: str = "HEAD", readers: Optional[dict] = None, out=None) -> int:
    out = out or sys.stdout
    p = pending(repo, base)
    if p is None:
        print("okuro: nothing pending — no unaccepted scheduler/runtime/GPU-lease change on "
              f"{base}", file=out)
        return 0
    verdict = evaluate(repo, p["sha"], readers=readers)
    print(json.dumps({"pending": p, **verdict}, indent=1, default=str), file=out)
    if verdict["ok"]:
        record({"sha": p["sha"], "at": time.time(), "by": "measured (accept)",
                "evidence": verdict["evidence"]})
        print(f"okuro: {p['sha'][:9]} accepted under real load", file=out)
        return 0
    return 1


def main(argv: Optional[list[str]] = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="python -m okuro.system.real_load")
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("gate", help="merge gate: refuse a class change on top of a pending one")
    g.add_argument("--repo", default=".")
    g.add_argument("--base", required=True)
    g.add_argument("--tree", required=True)
    a = sub.add_parser("accept", help="measure the pending change under real load and record it")
    a.add_argument("--repo", default=".")
    a.add_argument("--base", default="HEAD")
    s = sub.add_parser("status", help="print the pending change, if any")
    s.add_argument("--repo", default=".")
    s.add_argument("--base", default="HEAD")
    args = ap.parse_args(argv)
    repo = os.path.abspath(args.repo)
    if args.cmd == "gate":
        return gate(repo, args.base, args.tree)
    if args.cmd == "accept":
        return accept(repo, base=args.base)
    print(json.dumps(pending(repo, args.base), indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
