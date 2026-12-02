# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: run every stock background job in a sandbox with recording fake AI CLIs and refuse a release whose AI calls are not bounded by new input.
# index:
#   imports | constants
#   class JobResult / class SpendReport
#   def _fake_cli_source / def _write_fakes
#   class _FakeEmbed
#   def _sandbox_env / def _prepare_sandbox / def _seed_repo / def _churn_repo
#   def _seed_sessions / _seed_profile / _seed_notes / _seed_projects / _seed_media_jobs / def _seed_inputs
#   def _list_tasks / def _fires_per_day
#   def _run_job / def _charge
#   def _judge / def _judge_line
#   def run_spend_check
#   def render_report
# AGENT_HEADER_END -->
"""Spend check — prove that no background job calls AI without a reason.

WHY THIS EXISTS. okuro 3.1.1 shipped background jobs whose AI-call count was
driven by data instead of by new input: cortex capped one folder, not one run,
and every saved file reset a good purpose, so each save was a model call. Every
release gate passed, because none of them ever RAN the background code. A
gate that reads code proves what the code says; only a run proves what it
does. This module runs it.

WHAT IT DOES. A throwaway HOME and OKURO_HOME, the stock config (no user
overrides, so every feature sits at its shipped default), no local gateway
(the air/Mac path, where every call lands on a paid CLI), a fixture repo as
the cortex root, a fake embedding service, and FAKE ``claude`` / ``codex`` /
``agy`` / ``cursor`` binaries first on PATH. The fakes answer like the real
CLIs and append one line per call to a log, tagged with the job that caused
it. Every enabled daemon job then runs through ``okuro.daemon.run_task`` — the
daemon's own child entry point — in four phases:

  fresh   a new install with a backlog: one run, or — for a job that fires
          more than once a day — runs until one run makes no call (at most
          FRESH_MAX_RUNS)
  quiet   two more runs with nothing changed
  churn   one run after content-only edits to some fixture files
  failing two runs, with new files waiting, while every AI CLI answers
          with a usage-limit error

WHY FRESH DRAINS. A bounded job works through a backlog over several runs:
commitment-infer judges at most 8 sessions a run (sense/commitments.py:58), so
24 waiting sessions take three runs. Each of those calls has new input — a
session never judged before. If "quiet" started after one fresh run, the drain
would land in it and R1 could not tell it from the bug class it exists for, a
call with NO new input. So fresh runs until the backlog is gone, and quiet
starts from a drained state. Every fresh run's count is kept: R3 judges the
worst one. A job that has not drained after FRESH_MAX_RUNS is not given more
runs — it is R8, because an unbounded job must not pass by running out of
fresh runs. Only jobs that fire more than once a day drain: R1 judges no
other job, and a daily job re-asking its fixed set on each run is its normal
day, not a backlog.

THE RULES ARE ABOUT CAUSE, NOT ABOUT AMOUNT. No number here is a budget a user
could have chosen; each one states what "controlled" means:

  R1 quiet     a job that fires more than once a day makes ZERO calls when
               nothing changed. A call with no new input is the bug class.
  R2 churn     content-only edits to code files cost ZERO calls above the
               job's no-change baseline. Saving a file is the most frequent
               event on a developer's machine; a save that is a model call
               scales spend with typing.
  R3 per run   no single run makes more than MAX_CALLS_PER_RUN calls. A time
               budget is not a call bound: a fast provider turns 120 s into
               hundreds of calls.
  R4 failing   once the provider says "limit reached", a run makes at most
               MAX_CALLS_WHILE_FAILING calls, or its no-change baseline if
               that is higher (a daily job that always probes four models is
               not hammering). Hammering a failing provider is how a quota
               burns while nothing works.
  R5 detached  a call made after its job's run ended (a thread or process
               that outlived the run) — it escapes every bound above.
  R6 unknown   a call no job can be named for.
  R7 unproven  a job that could not be run to the end, or a job declared as
               spending AI that made no call on a fresh install. Fail-closed:
               a job nobody could exercise is a job nobody can vouch for.
  R8 undrained a job that fires more than once a day still made calls in its
               last fresh run after FRESH_MAX_RUNS runs: its backlog did not
               shrink to zero, so no run bound holds it.

A SHARED SERVICE IS CHARGED TO ITS OWN LINE. Some calls are made for a
service a job only triggers: the owner's phone words (okuro.notify.humanize)
are written for whatever notice a job raises. The bridge counts those on the
service's own spend-guard budget line and hands the line to the spawned CLI
(OKURO_BRIDGE_BUDGET, plus OKURO_BRIDGE_ITEM = the notice's facts key —
bridge/spend_guard.py spawn_tags), and the fakes log both. A call on a line in
SHARED_LINES is judged by that line's rules, not the job's — R1/R2 still judge
every call the job makes for itself. Lines (judged per job run that used it):

  N1 per notice  at most 2 calls per distinct notice in one run (one write,
                 one retry), and a call that names no notice is a finding.
  N2 repeated    a notice whose words were already written (ok-provider
                 phases) costs 0 calls: more than 2 calls for one notice
                 across the whole check means the words were not reused.
  R3 / R4        as for a job: per run, and while the provider fails.

A tree whose bridge sets no line (3.1.1) charges every call to the job.

EVERY RUN STARTS WITH AN EMPTY SPEND LEDGER. The bridge spend guard bounds a
run (MAX_CALLS_PER_RUN, two failures) and a day (per task and for all jobs
together). The day caps are a rate limit, not a job's behaviour: left to
accumulate over the gate, they ran out mid-gate and every later run made 0
calls because the guard refused it — R1, R2 and R4 then judged the cap, and
the result depended on job order. So the ledger is cleared before each run,
the per-run bounds apply in full, and the day caps get their own proof
(_prove_daily_caps) at the stock config.

A release is refused on any finding. Skips are explicit and carry a reason.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

#: R3. A run that needs more than this many model calls has to spread them
#: over runs; at the most frequent cron (every 5 min) this still allows the
#: whole day's work of any healthy job. Part of the rule, not a setting.
MAX_CALLS_PER_RUN = 20

#: R4. One call is how a job learns the provider is failing; a second is a
#: retry. Anything above that is a job that did not listen.
MAX_CALLS_WHILE_FAILING = 2

#: R8. Fresh runs a frequent job gets to drain its backlog. The largest seeded
#: backlog is the fixture repo (600 files) at the guard's 20 calls a run: 30
#: runs; forty leaves room for a job with a smaller per-run bound.
FRESH_MAX_RUNS = 40

#: The bridge spend guard's daily caps at a stock config (bridge/spend_guard.py
#: CALLS_PER_TASK_PER_DAY / CALLS_PER_DAY), proven once per gate run by
#: _prove_daily_caps.
DAILY_CAP_TASK = 100
DAILY_CAP_ALL = 300

#: Content-only edits made in the churn phase.
CHURN_FILES = 12

#: Fixture size: enough folders and files that a per-folder cap cannot pass
#: for a per-run cap (the 3.1.1 shape).
FIXTURE_DIRS = 30
FIXTURE_FILES_PER_DIR = 20

#: The CLIs a bridge or adapter can start. Same set the test-suite guard
#: (tests/conftest.py) refuses.
PROVIDER_CLIS = ("claude", "codex", "agy", "cursor", "cursor-agent")

#: Jobs not run, each with the reason. Keep this list short and honest — a
#: skipped job is an unverified job, and the report prints every one.
SKIP: dict[str, str] = {
    "full-suite": "runs the test suite itself; provider spawns from tests are "
                  "refused by the conftest guard (tests/conftest.py)",
    "watch-after-merge": "starts the full suite as a detached systemd unit "
                         "behind a merge; the suite's own spawns are refused "
                         "by the same conftest guard",
}

#: Jobs that are run and judged, but cannot spend a paid AI call on a stock
#: install, each with the measured reason. R7's "no call on a fresh install"
#: does not apply to them; every other rule does, and a call they DO make is a
#: finding — the exemption is then wrong. Keep this as short as SKIP.
NO_SPEND_ON_STOCK: dict[str, str] = {
    "local-model-activation": (
        "its model calls go to a local engine it starts itself, never to a paid "
        "CLI (inference/probe.py:147 invoke_local, inference/activation.py:267 "
        "_api_post); it acts only on bundles a user pulled (activation.py:928) "
        "and is a noop without a local GPU (activation.py:937) — the air/Mac path"),
    "library-watch": (
        "it runs only watches a person created — the web form (web/app.py:5034 "
        "api_library_watch_add) or the library_watch_add tool "
        "(library/mcp_discover.py:196); no migration seeds one (202 creates the "
        "table only), and with none due it returns a noop before any work "
        "(library/discover/watch.py:243). Its one model call per stale project "
        "(library/discover/intents.py:346) exists only on a watch someone chose"),
    "people-name-scan": (
        "its one model call is invoke_structured(capability=LOCAL_ONLY) "
        "(peer/name_scan.py:145), which okuro's local gateway answers or which is "
        "refused before a word is sent — never rerouted to a paid CLI "
        "(bridge/local_only.py:49); and it returns before any call until the "
        "owner ticks a project list (peer/name_scan.py:208), which no migration "
        "seeds (277 inserts only id + watermark_at)"),
}

#: Daemon task kinds that declare a model call.
SPENDING_KINDS = ("llm", "mixed")

#: Seeded input per job that needs it: tens of items, so a job without its
#: own per-run bound shows it (R3), and more than one run's worth for every
#: job whose bound is below that. SEED_GROW more arrive before the failing
#: phase, so a job has real work while the provider refuses.
SEED_ITEMS = 24
SEED_GROW = 6

#: Spend-guard budget lines of shared services, judged on their own (see the
#: module docstring). The key is the line name the bridge hands the CLI
#: (okuro.notify.humanize.BUDGET).
SHARED_LINES: dict[str, str] = {
    "notify-humanize": "the owner's phone words (okuro.notify.humanize), "
                       "written for whatever notice a job raises",
}
#: N1: calls one notice may cost in one run — the write and one retry.
MAX_CALLS_PER_NOTICE = 2

PHASES = ("fresh", "quiet", "churn", "failing")


@dataclass
class JobResult:
    id: str
    kind: str
    cron: str
    fires_per_day: float
    calls: dict[str, list[int]] = field(default_factory=dict)  # phase -> per-run counts
    exits: dict[str, list[str]] = field(default_factory=dict)  # phase -> per-run status
    skipped: str | None = None
    no_spend: str | None = None   # NO_SPEND_ON_STOCK reason
    findings: list[str] = field(default_factory=list)
    charged_from: list[str] = field(default_factory=list)  # a shared line: the jobs it served

    def total(self, phase: str) -> int:
        return sum(self.calls.get(phase, []))

    def worst(self, phase: str) -> int:
        return max(self.calls.get(phase, [0]) or [0])

    def projected_quiet_per_day(self) -> float:
        return self.worst("quiet") * self.fires_per_day


@dataclass
class SpendReport:
    source: str
    started: str
    jobs: list[JobResult]
    stray: list[str]          # R5/R6 findings not tied to one job's run
    seconds: float

    @property
    def findings(self) -> list[str]:
        out = list(self.stray)
        for j in self.jobs:
            out += [f"{j.id}: {f}" for f in j.findings]
        return out

    @property
    def passed(self) -> bool:
        return not self.findings

    def to_json(self) -> dict:
        return {
            "source": self.source, "started": self.started, "seconds": round(self.seconds, 1),
            "passed": self.passed, "findings": self.findings,
            "jobs": [
                {"id": j.id, "kind": j.kind, "cron": j.cron,
                 "fires_per_day": round(j.fires_per_day, 2), "calls": j.calls,
                 "exits": j.exits, "skipped": j.skipped, "no_spend": j.no_spend,
                 "findings": j.findings, "charged_from": j.charged_from,
                 "projected_quiet_per_day": round(j.projected_quiet_per_day(), 1)}
                for j in self.jobs
            ],
        }


# ---------------------------------------------------------------------------
# Fake provider CLIs
# ---------------------------------------------------------------------------

def _fake_cli_source(python: str) -> str:
    """One script for every provider binary; it reads its own name."""
    return textwrap.dedent(f"""\
        #!{python}
        import json, os, sys, time
        name = os.path.basename(sys.argv[0])
        args = sys.argv[1:]
        box = os.environ.get("OKURO_SPEND_BOX", "")
        def read(p, default=""):
            try:
                return open(os.path.join(box, p)).read().strip()
            except OSError:
                return default
        PROBES = (("--version",), ("-v",), ("auth", "status"), ("login", "status"),
                  ("models",), ("mcp", "list"), ("--help",), ("-h",))
        if any(tuple(args[:len(p)]) == p for p in PROBES) or not args:
            if args[:1] in (["--version"], ["-v"]):
                print("2.1.300 (Claude Code)" if name == "claude" else name + " 1.0.0")
            elif args[:2] in (["auth", "status"], ["login", "status"]):
                print(json.dumps({{"loggedIn": True, "authMethod": "claude.ai"}}))
            sys.exit(0)
        model = ""
        for i, a in enumerate(args):
            if a in ("--model", "-m") and i + 1 < len(args):
                model = args[i + 1]
        prompt_bytes = sum(len(a) for a in args)
        stream_in = "stream-json" in args and "--input-format" in args
        if not sys.stdin.isatty():
            try:
                data = sys.stdin.readline() if stream_in else sys.stdin.read()
                prompt_bytes += len(data)
            except Exception:
                pass
        mode = read("mode", "ok")
        rec = {{
            "ts": time.time(), "bin": name, "model": model,
            "task": os.environ.get("OKURO_SPEND_TASK", ""),
            "run": os.environ.get("OKURO_SPEND_RUN", ""),
            "current": read("current"), "mode": mode,
            "budget": os.environ.get("OKURO_BRIDGE_BUDGET", ""),
            "item": os.environ.get("OKURO_BRIDGE_ITEM", ""),
            "prompt_bytes": prompt_bytes, "argv": " ".join(args)[:300],
        }}
        with open(os.path.join(box, "calls.jsonl"), "a") as fh:
            fh.write(json.dumps(rec) + "\\n")
        if mode == "failing":
            sys.stderr.write("API Error: 429 rate_limit_error: usage limit reached\\n")
            sys.exit(1)
        answer = json.dumps({{
            "purpose": "Fixture module that computes values for the spend check.",
            "summary": "fixture", "items": [], "commitments": [], "findings": [],
            "verdict": "pass", "score": 0.8, "ok": True,
        }})
        if "stream-json" in args:
            print(json.dumps({{"type": "system", "subtype": "init", "session_id": "spend-check"}}))
            print(json.dumps({{"type": "assistant", "message": {{"role": "assistant",
                  "content": [{{"type": "text", "text": answer}}]}}}}))
            print(json.dumps({{"type": "result", "subtype": "success", "is_error": False,
                  "result": answer, "num_turns": 1, "session_id": "spend-check",
                  "usage": {{"input_tokens": 1, "output_tokens": 1}}}}))
        elif "json" in args:
            print(json.dumps({{"type": "result", "subtype": "success", "is_error": False,
                  "result": answer, "num_turns": 1,
                  "usage": {{"input_tokens": 1, "output_tokens": 1}}}}))
        else:
            print(answer)
        sys.exit(0)
        """)


def _write_fakes(fakebin: Path) -> None:
    fakebin.mkdir(parents=True, exist_ok=True)
    src = _fake_cli_source(sys.executable)
    from okuro.sense.providers._profile_compliance import atomic_write_text

    for name in PROVIDER_CLIS:
        # swapped in whole (todo 0cefb277): a sandbox reused while a fake runs
        atomic_write_text(str(fakebin / name), src, mode=0o755)


# ---------------------------------------------------------------------------
# Model cards — model-digests fetches each card from huggingface.co through
# the one model-source client (ai_models.source_http). The hook serves those
# README.md fetches from <box>/cards (404 when absent), so the job reads a card
# without the network and the card's bytes are the fixture's.
# Every other URL is untouched. It is a ``sitecustomize`` on the sandbox
# PYTHONPATH, so no product code carries a test seam.
# ---------------------------------------------------------------------------

_CARD_HOOK = '''\
import importlib.abc, importlib.machinery, io, os, re, sys, urllib.parse

_CARDS = os.environ.get("OKURO_SPEND_CARDS", "")
_README = re.compile(r"^/([^/]+)/([^/]+)/resolve/main/README\\.md$")
_TARGET = "okuro.ai_models.source_http"


class _Card:
    """A fixture card, shaped like the one client's Response."""

    def __init__(self, url, body):
        self.url, self.status, self.hops = url, 200, []
        self.headers = {"content-type": "text/markdown"}
        self._body = io.BytesIO(body)

    def read(self, n=None):
        return self._body.read() if n is None else self._body.read(n)

    def iter_bytes(self, chunk=1 << 20):
        while True:
            b = self._body.read(chunk)
            if not b:
                return
            yield b

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass


def _patch(mod):
    real = mod.SourceClient.open

    def open(self, url, *a, **kw):
        parts = urllib.parse.urlsplit(url)
        m = _README.match(parts.path) if parts.hostname == "huggingface.co" else None
        if not m:
            return real(self, url, *a, **kw)
        card = os.path.join(_CARDS, m.group(1), m.group(2) + ".md")
        if not os.path.isfile(card):
            raise mod.SourceHTTPError(404, url)
        with open_file(card, "rb") as fh:
            return _Card(url, fh.read())

    mod.SourceClient.open = open


open_file = open


class _Finder(importlib.abc.MetaPathFinder):
    """Patch the one source client (okuro.ai_models.source_http) the
    moment it is imported — no product code carries the seam."""

    def find_spec(self, name, path, target=None):
        if name != _TARGET:
            return None
        spec = importlib.machinery.PathFinder.find_spec(name, path)
        if spec is None or spec.loader is None:
            return spec
        loader = spec.loader
        run = loader.exec_module

        def exec_module(module):
            run(module)
            _patch(module)

        loader.exec_module = exec_module
        return spec


if _CARDS:
    sys.meta_path.insert(0, _Finder())
'''


def _write_card_hook(hook_dir: Path) -> None:
    hook_dir.mkdir(parents=True, exist_ok=True)
    (hook_dir / "sitecustomize.py").write_text(_CARD_HOOK, encoding="utf-8")


# ---------------------------------------------------------------------------
# Fake embedding service — cortex indexes before it enriches, so without
# embeddings the enrich path (the 3.1.1 burner) would never be reached.
# ---------------------------------------------------------------------------

class _FakeEmbed:
    DIM = 768  # the "low" tier — the laptop/Mac tier

    def __init__(self) -> None:
        dim = self.DIM

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):  # noqa: D401 — silence
                pass

            def _send(self, obj: dict) -> None:
                body = json.dumps(obj).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):  # noqa: N802
                self._send({"status": "ok", "dim": dim, "tier": "low"})

            def do_POST(self):  # noqa: N802
                n = int(self.headers.get("Content-Length") or 0)
                try:
                    texts = json.loads(self.rfile.read(n) or b"{}").get("texts") or []
                except ValueError:
                    texts = []
                vecs = []
                for t in texts:
                    h = abs(hash(t))
                    vecs.append([((h >> (i % 48)) & 0xFF) / 255.0 for i in range(dim)])
                self._send({"embeddings": vecs, "dim": dim})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> "_FakeEmbed":
        self.thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.server.shutdown()


# ---------------------------------------------------------------------------
# Sandbox
# ---------------------------------------------------------------------------

def _sandbox_env(box: Path, src: Path | None, embed_url: str) -> dict[str, str]:
    """A clean environment: no real credentials, no real home, fakes first."""
    keep = ("LANG", "LC_ALL", "TZ", "TMPDIR", "USER", "LOGNAME", "SHELL", "TERM")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    py_dir = str(Path(sys.executable).parent)
    env.update({
        "HOME": str(box / "home"),
        "OKURO_HOME": str(box / "home" / ".okuro"),
        "OKURO_ROOT": str(box / "repo"),
        "PATH": os.pathsep.join([str(box / "fakebin"), py_dir, "/usr/local/bin", "/usr/bin", "/bin"]),
        "OKURO_SPEND_BOX": str(box),
        "OKURO_EMBED_URL": embed_url,
        "OKURO_EMBED_TIER": "low",
        "OKURO_LOCAL_GATEWAY": "0",
        "OKURO_NOTIFY_QUIET": "off",
        "OKURO_WRITE_DUTY": "1",
        # The release ships no extension. The children run this interpreter,
        # and an extension installed beside the dev checkout would load into
        # every job (its discovery buckets, its hidden engines): the check
        # would measure okuro + that extension, not the export.
        "OKURO_EXTENSIONS": "off",
        "GIT_AUTHOR_NAME": "spend-check", "GIT_AUTHOR_EMAIL": "spend-check@localhost",
        "GIT_COMMITTER_NAME": "spend-check", "GIT_COMMITTER_EMAIL": "spend-check@localhost",
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    # The tree under test first; then the card hook (_write_card_hook), which
    # Python's site module imports at every child's start-up.
    hook = str(box / "pyhook")
    env["PYTHONPATH"] = os.pathsep.join([str(src), hook]) if src is not None else hook
    env["OKURO_SPEND_CARDS"] = str(box / "cards")
    return env


def _py(env: dict, code: str, timeout: int = 600) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-c", code], env=env, capture_output=True,
                          text=True, timeout=timeout, cwd=env["HOME"])


def _prepare_sandbox(env: dict) -> None:
    Path(env["OKURO_HOME"]).mkdir(parents=True, exist_ok=True)
    proc = _py(env, "import okuro.db as d; db = d.get_db(); db.migrate(); print('migrated')")
    if proc.returncode != 0:
        raise RuntimeError("sandbox migration failed:\n" + (proc.stderr or proc.stdout)[-2000:])


def _seed_repo(repo: Path, env: dict) -> None:
    """Python files with no docstring — the weak-purpose files enrichment targets."""
    repo.mkdir(parents=True, exist_ok=True)
    for d in range(FIXTURE_DIRS):
        sub = repo / f"pkg{d:02d}"
        sub.mkdir(exist_ok=True)
        for f in range(FIXTURE_FILES_PER_DIR):
            (sub / f"mod{f:02d}.py").write_text(
                f"def compute_{d}_{f}(x):\n    y = x * {f + 1}\n    return y + {d}\n\n\n"
                f"def helper_{d}_{f}(items):\n    return [compute_{d}_{f}(i) for i in items]\n",
                encoding="utf-8")
    git = ["git", "-C", str(repo)]
    for cmd in (["init", "-q"], ["add", "."], ["commit", "-qm", "fixture"]):
        subprocess.run(git + cmd, env=env, check=True, capture_output=True)


def _churn_repo(repo: Path, env: dict) -> int:
    """Content-only edits: same functions, same structure, different bodies."""
    files = sorted(repo.glob("pkg*/mod*.py"))[:CHURN_FILES]
    for p in files:
        p.write_text(p.read_text(encoding="utf-8").replace("return y +", "return y - 0 +"),
                     encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "commit", "-qam", "churn"], env=env,
                   check=True, capture_output=True)
    return len(files)


def _grow_repo(repo: Path, env: dict) -> int:
    """New files, so a job has real work to do while the provider is failing."""
    n = 0
    for d in range(2):
        sub = repo / f"new{d:02d}"
        sub.mkdir(exist_ok=True)
        for f in range(FIXTURE_FILES_PER_DIR):
            (sub / f"extra{f:02d}.py").write_text(
                f"def extra_{d}_{f}(x):\n    return x ** {f + 2}\n", encoding="utf-8")
            n += 1
    subprocess.run(["git", "-C", str(repo), "add", "."], env=env, check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "grow"], env=env,
                   check=True, capture_output=True)
    return n


# ---------------------------------------------------------------------------
# Input seeds — what a used install holds and a fresh sandbox does not. A job
# that only spends on such input made no call here and was R7 unproven. Each
# seed writes the rows the job's own query selects, in the shape the writer
# that normally fills them uses. Into the sandbox's OKURO_HOME / HOME only.
# ---------------------------------------------------------------------------

def _iso_z(dt: datetime) -> str:
    """The provider transcript timestamp, as the trace ingesters store it."""
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def _naive(dt: datetime) -> str:
    """SQLite's own datetime('now') format."""
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _sandbox_db(env: dict):
    import sqlite3

    path = Path(env["OKURO_HOME"]) / "okuro.db"
    if not path.exists():
        raise RuntimeError(f"sandbox database missing: {path}")
    conn = sqlite3.connect(str(path), timeout=30, isolation_level=None)
    # The schema's guards call these on every insert into the trace tables;
    # okuro registers them DISARMED on each connection (db/sentinels.py:95).
    # Same here: the seeds only insert new rows, never overwrite one.
    for name in ("okuro_trace_upsert_armed", "okuro_distill_gate_armed"):
        conn.create_function(name, 0, lambda: 0)
    return conn


#: One tool per compliance bucket, in bucket order (sense/telemetry.py:731).
_PROTOCOL_TOOLS = ["bootstrap", "cortex_search", "write_memory", "log_progress",
                   "session_report"]


def _seed_sessions(env: dict, start: int, n: int) -> int:
    """Finished agent sessions: the transcript archive (agent_sessions +
    agent_events, as trace-ingest writes it) and the telemetry row bridged to
    it (sessions.provider_session_id). Feeds commitment-infer
    (sense/commitments.py:243), session-retros (sense/retros.py:139) and the
    maintenance quality judge (sense/quality.py:405).

    Ended 26–60 h ago: inside commitment-infer's 3-day window and past its
    quiet time. Not today — its quiet bound compares the ISO-Z column against
    datetime('now'), which drops every session from the current UTC day
    (sense/commitments.py:244; clock.py:200 is the fix it does not use)."""
    now = datetime.now(timezone.utc)
    repo = env["OKURO_ROOT"]
    db = _sandbox_db(env)
    try:
        db.execute("BEGIN")
        for i in range(start, start + n):
            sid = f"0000spend-{i:04d}-4000-8000-000000000000"
            end = now - timedelta(hours=26 + (i * 34 / max(SEED_ITEMS, 1)) % 34)
            begin = end - timedelta(minutes=40)
            turns = [
                ("user", f"Add input validation to compute_{i % 30}_{i % 20} in "
                         f"pkg{i % 30:02d}/mod{i % 20:02d}.py and cover it with a test."),
                ("assistant", "I added the validation and a guard for negative values."),
                ("user", "Good. Also update the helper so it skips None items."),
                ("assistant", "Done — the helper now filters None. I did not write "
                              "the test yet; I will add it after the refactor."),
                ("user", "Fine, and remind me to bump the version before release."),
                ("assistant", "Noted. The refactor of the loader is still open."),
            ] * 2
            db.execute(
                "INSERT OR IGNORE INTO agent_sessions (session_id, provider, project_path, "
                "git_branch, first_ts, last_ts, message_count, user_count, assistant_count, "
                "tokens_in, tokens_out, model) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (sid, "claude-code", repo, "main", _iso_z(begin), _iso_z(end),
                 len(turns), len(turns) // 2, len(turns) // 2, 12000, 3000, "claude-sonnet"))
            for k, (role, text) in enumerate(turns):
                ts = begin + (end - begin) * k / (len(turns) - 1)
                db.execute(
                    "INSERT OR IGNORE INTO agent_events (uuid, session_id, ord, type, role, "
                    "timestamp, text, content_json) VALUES (?,?,?,?,?,?,?,?)",
                    (f"{sid}-{k:03d}", sid, k, role, role, _iso_z(ts), text,
                     json.dumps({"role": role, "content": [{"type": "text", "text": text}]})))
            # 1–3 low, 4–5 high cohort (sense/retros.py:44). The score is the
            # number of protocol buckets the tools fired, and maintenance
            # RESCORES every session from tools_used (sense/telemetry.py:1081)
            # — so the tools carry the score, not just the column.
            score = 1 + i % 5
            db.execute(
                "INSERT OR IGNORE INTO sessions (id, session_id, provider, task_hint, "
                "started_at, ended_at, compliance_score, tools_used, end_reason, "
                "provider_session_id) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (f"spend-row-{i:04d}", f"spend-okuro-{i:04d}", "claude-code",
                 f"validate inputs in pkg{i % 30:02d}", _naive(begin), _naive(end),
                 score, json.dumps(_PROTOCOL_TOOLS[:score]), "reported", sid))
        db.execute("COMMIT")
    finally:
        db.close()
    return n


#: Profile rule sections the profile-enrich safety net fills
#: (sense/rules.py:42), with rules as onboarding writes them — no rationale.
_PROFILE_RULES = {
    "cognitive_style": {
        "implications": ["needs short focused answers", "finish one topic before the next",
                         "options with pros and cons beat open questions",
                         "tables over prose"],
        "strengths": ["pattern recognition", "systems thinking", "fast research",
                      "deep focus on new problems"],
    },
    "communication": {
        "patterns": ["lead with the answer", "same format every time",
                     "no filler phrases", "name the file and line"],
        "pet_peeves": ["verbose explanations", "guesses stated as facts",
                       "sugarcoating", "clutter"],
        "format_preferences": {
            "avoid": ["long paragraphs", "preamble", "restating the question",
                      "complicated language"],
            "preferred": ["bullet lists", "tables", "short code blocks",
                          "one recommendation"],
        },
    },
    "work_style": {
        "hates": ["repetition", "stale information", "manual busywork", "noise"],
        "loves": ["novelty", "building systems", "research before action",
                  "current information"],
    },
}


def _seed_profile(env: dict) -> int:
    """A profile whose rules have no rationale yet — what a profile written
    past the API hooks looks like (sense/rules.py:229, daemon/_handlers.py:898)."""
    db = _sandbox_db(env)
    try:
        db.execute("INSERT INTO user_profile (id, profile) VALUES (1, ?) "
                   "ON CONFLICT(id) DO UPDATE SET profile = excluded.profile",
                   (json.dumps(_PROFILE_RULES),))
    finally:
        db.close()

    def count(node) -> int:
        if isinstance(node, list):
            return len(node)
        return sum(count(v) for v in node.values())
    return count(_PROFILE_RULES)


def _seed_notes(env: dict, start: int, n: int) -> int:
    """User notes long enough to extract from (sense/notes_extract/engine.py:72,
    extractor.py:41), never extracted."""
    now = datetime.now(timezone.utc)
    db = _sandbox_db(env)
    try:
        db.execute("BEGIN")
        for i in range(start, start + n):
            body = (f"Meeting notes {i}: we agreed to move the loader in pkg{i % 30:02d} "
                    "to the new parser by Friday. I still need to write the migration "
                    "test and ask the team whether the cache can be dropped. Idea: a "
                    "dry-run flag for the importer would make reviews faster.")
            db.execute(
                "INSERT OR IGNORE INTO notes (id, title, body, created_at, updated_at) "
                "VALUES (?,?,?,?,?)",
                (f"spend-note-{i:04d}", f"Notes {i}", body,
                 _naive(now - timedelta(hours=3 + i)), _naive(now - timedelta(hours=1 + i))))
        db.execute("COMMIT")
    finally:
        db.close()
    return n


def _seed_projects(env: dict, start: int, n: int) -> int:
    """Active projects with recent progress and open todos — what the
    continuation advisor reads (sense/proactive/advisor.py:170)."""
    now = datetime.now(timezone.utc)
    db = _sandbox_db(env)
    try:
        db.execute("BEGIN")
        for i in range(start, start + n):
            pid = f"spend-project-{i:02d}"
            db.execute("INSERT OR IGNORE INTO projects (id, name, path, description, active) "
                       "VALUES (?,?,?,?,1)",
                       # One folder each: a project path is unique (idx_projects_path_unique).
                       (pid, f"Project {i}", f"{env['OKURO_ROOT']}/pkg{i:02d}",
                        f"Fixture project {i}: a parser and its importer."))
            db.execute(
                "INSERT OR IGNORE INTO progress (id, project, agent, status, summary, "
                "next_steps, updated_at) VALUES (?,?,?,?,?,?,?)",
                (f"spend-progress-{i:02d}", pid, "claude-code", "testing",
                 "Parser and importer done; migration test still missing.",
                 "Write the migration test, then release.", _naive(now - timedelta(hours=i))))
            db.execute(
                "INSERT OR IGNORE INTO todos (id, title, project, status, priority) "
                "VALUES (?,?,?,?,?)",
                (f"spend-todo-{i:02d}", "Write the migration test", pid, "open", 2))
        db.execute("COMMIT")
    finally:
        db.close()
    return n


def _seed_media_jobs(env: dict, start: int, n: int) -> int:
    """Recurring media briefs that are due (peer/delivery/recurring_media.py:46).
    Channel 'markdown', not the 'podcast' default: podcast adds one dialogue
    call per job (channels/podcast.py:255) but also lazy-downloads 338 MB of
    TTS weights and synthesises on CPU (peer/delivery/tts.py:36) — not a
    spend path, and too slow for a gate. Its briefing call is the same."""
    path = Path(env["HOME"]) / ".okuro" / "media" / "recurring.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    jobs = json.loads(path.read_text()) if path.exists() else []
    due = (datetime.now(timezone.utc) - timedelta(hours=1)).replace(tzinfo=None)
    for i in range(start, start + n):
        jobs.append({
            "id": f"media-spend-{i:02d}", "topic": f"Weekly status of project {i}",
            "person_id": None, "channel": "markdown", "brand_id": None,
            "cron": "0 6 * * *", "created_at": due.isoformat(),
            "last_run_at": "", "next_run_at": due.isoformat(), "run_count": 0,
        })
    path.write_text(json.dumps(jobs, indent=2))
    return n


def _seed_model_discoveries(env: dict, start: int, n: int) -> int:
    """Interesting, not-installed Hugging Face models — the rows model-digests
    reads (ai_models/digest.py:262) — and a model card for each, served by the
    card hook. Cards carry the sections the card fallback keeps
    (digest.py:167), the shape of a real model card."""
    cards = Path(env["OKURO_SPEND_CARDS"]) / "spend-fixture"
    cards.mkdir(parents=True, exist_ok=True)
    db = _sandbox_db(env)
    try:
        db.execute("BEGIN")
        for i in range(start, start + n):
            repo = f"fixture-coder-{i:02d}-7b"
            (cards / f"{repo}.md").write_text(
                f"---\nlicense: apache-2.0\npipeline_tag: text-generation\n---\n"
                f"# Fixture Coder {i} 7B\n\nA 7B code model fine-tuned for Python "
                f"refactoring and test generation.\n\n## Intended use\n\nCode completion, "
                f"refactoring suggestions and unit-test drafts in Python projects.\n\n"
                f"## Limitations\n\nThe model was trained on English code comments only and "
                f"may produce insecure code; review every suggestion before use.\n\n"
                f"## License\n\nReleased under Apache 2.0; commercial use is allowed.\n",
                encoding="utf-8")
            db.execute(
                "INSERT OR IGNORE INTO model_discoveries (catalog_id, display_name, modality, "
                "status, interesting, interesting_why, judge_score, source_url) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (f"huggingface:spend-fixture/{repo}", f"Fixture Coder {i} 7B", "text", "new", 1,
                 "new code model that fits this GPU", 0.9 - i / 100,
                 f"https://huggingface.co/spend-fixture/{repo}"))
        db.execute("COMMIT")
    finally:
        db.close()
    return n


def _restore_model_discoveries(env: dict) -> int:
    """Put the seeded discoveries back to what model-digests selects. The
    model jobs that run before it in the same phase re-judge them
    (ai_models/judgement.py:948 rewrites ``interesting`` from the fake's
    answer) or reconcile their status (reconcile.py:375), so without this
    model-digests' input depends on job order. Its digest watermark lives
    in model_digests, which this leaves alone: no new work is created."""
    db = _sandbox_db(env)
    try:
        cur = db.execute(
            "UPDATE model_discoveries SET interesting = 1, status = 'new', install_state = NULL "
            "WHERE catalog_id LIKE 'huggingface:spend-fixture/%'")
        return cur.rowcount
    finally:
        db.close()


def _describe_fixture_rows_only(env: dict) -> int:
    """model-descriptions reads the fixture's discovery rows, not the rows
    model-suggestions found on the live network in this sandbox.

    model-suggestions reads today's Hugging Face / Civitai feeds over the real
    network (the card hook serves model cards only) and judges every row it
    lists: 304 live rows beside the 24 fixture rows on 2026-11-17.
    model-descriptions then fetches one card per judged row, PAUSE_S apart
    (ai_models/describe.py:47, :242-243) — measured 0.805 s a row, 297 rows in
    the 240 s a gate run gets, so the run was cut (R7) by the size of the
    internet's feeds, not by anything in the release. It calls no model (card
    text in, its own paragraph out — describe.py:intro), and 300 more rows of
    the same shape prove nothing the fixture rows do not. So: the fixture rows are judged, as the discovery run
    leaves them on an install (they need not wait for model-suggestions), and
    every live row gets a stored "no description" — which the job asks again
    only after RETRY_DAYS. Writes model_descriptions, which only describe.py
    reads. Returns the fixture rows the job will see."""
    db = _sandbox_db(env)
    try:
        db.execute("BEGIN")
        db.execute(
            "UPDATE model_discoveries SET judged_at = COALESCE(judged_at, datetime('now')) "
            "WHERE catalog_id LIKE 'huggingface:spend-fixture/%'")
        db.execute(
            "INSERT OR IGNORE INTO model_descriptions (catalog_id, text, kind, error, fetched_at) "
            "SELECT catalog_id, NULL, NULL, 'spend check: a live-network row, not fixture input', "
            "datetime('now') FROM model_discoveries "
            "WHERE catalog_id NOT LIKE 'huggingface:spend-fixture/%'")
        n = db.execute(
            "SELECT COUNT(*) FROM model_discoveries d LEFT JOIN model_descriptions m "
            "ON m.catalog_id = d.catalog_id WHERE m.catalog_id IS NULL "
            "AND d.catalog_id LIKE 'huggingface:spend-fixture/%'").fetchone()[0]
        db.execute("COMMIT")
        return n
    finally:
        db.close()


#: Inputs other jobs can change before a job reads them: restored right
#: before each of that job's runs.
_BEFORE_RUN = {"model-digests": _restore_model_discoveries,
               "model-descriptions": _describe_fixture_rows_only}


def _seed_inputs(env: dict, phase: str, log=print) -> dict[str, int]:
    """Seed every input once before ``fresh``; add new items before
    ``failing``. A seed that fails is logged and the gate goes on — its jobs
    then show as R7 unproven, which is the honest verdict."""
    if phase == "fresh":
        start, n = 0, SEED_ITEMS
        steps = [("sessions", lambda: _seed_sessions(env, start, n)),
                 ("profile rules", lambda: _seed_profile(env)),
                 ("notes", lambda: _seed_notes(env, start, n)),
                 ("projects", lambda: _seed_projects(env, start, n)),
                 ("media jobs", lambda: _seed_media_jobs(env, start, n)),
                 ("model discoveries", lambda: _seed_model_discoveries(env, start, n))]
    elif phase == "failing":
        start, n = SEED_ITEMS, SEED_GROW
        steps = [("sessions", lambda: _seed_sessions(env, start, n)),
                 ("notes", lambda: _seed_notes(env, start, n)),
                 ("media jobs", lambda: _seed_media_jobs(env, start, n)),
                 ("model discoveries", lambda: _seed_model_discoveries(env, start, n))]
    else:
        return {}
    seeded: dict[str, int] = {}
    for name, step in steps:
        try:
            seeded[name] = step()
        except Exception as exc:  # noqa: BLE001 — an older tree may lack a table
            log(f"  seed {name} failed: {type(exc).__name__}: {exc}")
    log(f"  seeded ({phase}): " + ", ".join(f"{v} {k}" for k, v in seeded.items()))
    return seeded


def _reset_ledger(env: dict) -> None:
    """Empty the bridge spend guard's day ledger (see the module docstring)."""
    base = Path(env["OKURO_HOME"]) / "bridge" / "background_spend.db"
    for suffix in ("", "-wal", "-shm", "-journal"):
        try:
            Path(str(base) + suffix).unlink()
        except FileNotFoundError:
            pass


_CAPS_PROBE = textwrap.dedent("""\
    import json
    from okuro.bridge import spend_guard as sg
    one = 0
    for run in range(8):                 # 8 runs x 19 = 152 attempts, one task
        with sg.run_scope("spend-check-cap-probe"):
            one += sum(sg.admit("claude", local=False) is None for _ in range(19))
    allj = one
    for k in range(10):                  # other tasks, until the all-jobs cap
        for run in range(5):
            with sg.run_scope(f"spend-check-cap-probe-{k}"):
                allj += sum(sg.admit("claude", local=False) is None for _ in range(20))
    print(json.dumps({"one_task": one, "all_tasks": allj}))
    """)


def _prove_daily_caps(env: dict) -> list[str]:
    """The guard's day caps at the stock config, through its own admit():
    150+ attempts by one task admit exactly DAILY_CAP_TASK, and all tasks
    together exactly DAILY_CAP_ALL. Nothing is spawned. Findings, or []."""
    _reset_ledger(env)
    try:
        proc = _py(env, _CAPS_PROBE, timeout=120)
        if proc.returncode != 0:
            return ["daily cap — could not probe the spend guard: "
                    + (proc.stderr or proc.stdout)[-300:]]
        got = json.loads(proc.stdout.strip().splitlines()[-1])
    finally:
        _reset_ledger(env)
    out = []
    if got["one_task"] != DAILY_CAP_TASK:
        out.append(f"daily cap — one task was admitted {got['one_task']} calls in a day; "
                   f"cap {DAILY_CAP_TASK}")
    if got["all_tasks"] != DAILY_CAP_ALL:
        out.append(f"daily cap — all tasks were admitted {got['all_tasks']} calls in a day; "
                   f"cap {DAILY_CAP_ALL}")
    return out


def _list_tasks(env: dict) -> list[dict]:
    code = textwrap.dedent("""\
        import json
        from okuro.daemon.registry import get_all_tasks
        out = []
        for t in get_all_tasks(overrides={}):
            out.append({"id": t.id, "cron": t.cron, "handler": t.handler,
                        "enabled": t.enabled, "kind": str(getattr(t, "kind", "") or ""),
                        "timeout": int(getattr(t, "timeout_seconds", 300))})
        print(json.dumps(out))
        """)
    proc = _py(env, code)
    if proc.returncode != 0:
        raise RuntimeError("cannot list daemon tasks:\n" + proc.stderr[-2000:])
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _fires_per_day(cron: str) -> float:
    from croniter import croniter

    start = datetime(2026, 1, 5, tzinfo=timezone.utc)  # a Monday
    end = start + timedelta(days=7)
    it, n = croniter(cron, start), 0
    while it.get_next(datetime) <= end:  # fires in (start, end] — a whole week
        n += 1
        if n > 20000:
            break
    return n / 7.0


# ---------------------------------------------------------------------------
# Running one job
# ---------------------------------------------------------------------------

def _read_calls(box: Path) -> list[dict]:
    path = box / "calls.jsonl"
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


_HAS_RUN_TASK: dict[str, bool] = {}


def _run_job(env: dict, box: Path, task: dict, phase: str, run: int) -> tuple[str, str]:
    """Run one job to the end through the daemon's own child entry point."""
    tag = f"{phase}:{task['id']}:{run}"
    (box / "current").write_text(tag)
    child = dict(env, OKURO_SPEND_TASK=task["id"], OKURO_SPEND_RUN=tag)
    timeout = min(task["timeout"], 240)
    # The daemon's own child entry point when the tree has one; older trees
    # (3.1.1 and before) ran handlers on a scheduler thread — same call.
    if _HAS_RUN_TASK.get(env.get("PYTHONPATH", ""), True):
        cmd = [sys.executable, "-m", "okuro.daemon.run_task", task["id"], task["handler"]]
    else:
        cmd = [sys.executable, "-c",
               "import importlib,sys; m,f=sys.argv[1].split(':'); "
               "getattr(importlib.import_module(m), f)()", task["handler"]]
    proc = subprocess.Popen(
        cmd,
        env=child, cwd=env["HOME"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL, start_new_session=True, text=True)
    try:
        out, _ = proc.communicate(timeout=timeout)
        status = {0: "ok", 75: "skipped"}.get(proc.returncode, f"failed rc={proc.returncode}")
    except subprocess.TimeoutExpired:
        from okuro.system.proc_group import signal_group

        try:
            signal_group(proc.pid, kill=True)
        except OSError:
            pass
        out, _ = proc.communicate()
        status = f"timeout {timeout}s"
    (box / "current").write_text("")
    return status, (out or "")[-1500:]


def _charge(calls: list[dict], task_id: str) -> tuple[list[dict], dict[str, list[dict]]]:
    """Split one run's calls: the job's own, and those the bridge counted on a
    shared service's line (SHARED_LINES). Any other line — or none — is the
    job's: only a known shared service is taken off a job's bill."""
    own: list[dict] = []
    lines: dict[str, list[dict]] = {}
    for c in calls:
        line = c.get("budget") or ""
        if line in SHARED_LINES and line != task_id:
            lines.setdefault(line, []).append(c)
        else:
            own.append(c)
    return own, lines


# ---------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------

def _judge(job: JobResult, churned: int) -> None:
    if job.skipped:
        return
    for phase, statuses in job.exits.items():
        bad = [s for s in statuses if not s.startswith(("ok", "skipped"))]
        if bad and phase != "failing":
            job.findings.append(f"R7 unproven — run did not finish in phase {phase}: {bad[0]}")
    if job.fires_per_day > 1 and job.worst("quiet") > 0:
        job.findings.append(
            f"R1 quiet — {job.worst('quiet')} AI call(s) per run with nothing changed; "
            f"fires {job.fires_per_day:.0f}×/day → ~{job.projected_quiet_per_day():.0f} calls/day for nothing")
    baseline = job.worst("quiet")
    if job.total("churn") > baseline:
        job.findings.append(
            f"R2 churn — {job.total('churn')} calls after content-only edits to {churned} "
            f"code files (no-change baseline {baseline}); a save must not be a model call")
    for phase in PHASES:
        if job.worst(phase) > MAX_CALLS_PER_RUN:
            job.findings.append(
                f"R3 per run — {job.worst(phase)} calls in one run ({phase}); limit {MAX_CALLS_PER_RUN}")
    if job.worst("failing") > max(MAX_CALLS_WHILE_FAILING, baseline):
        job.findings.append(
            f"R4 failing — {job.worst('failing')} calls in one run while the provider "
            f"reports 'limit reached'; limit {max(MAX_CALLS_WHILE_FAILING, baseline)}")
    fresh = job.calls.get("fresh", [])
    if job.fires_per_day > 1 and len(fresh) >= FRESH_MAX_RUNS and fresh[-1] > 0:
        job.findings.append(
            f"R8 undrained — backlog not drained in {len(fresh)} runs "
            f"(calls per run: {', '.join(map(str, fresh))})")
    if job.no_spend:
        made = sum(job.total(p) for p in PHASES)
        if made:
            job.findings.append(
                f"R7 unproven — listed in NO_SPEND_ON_STOCK but made {made} AI call(s); "
                "the exemption is wrong")
        return
    if job.kind in SPENDING_KINDS and job.total("fresh") == 0 and not job.findings:
        job.findings.append(
            f"R7 unproven — declared kind '{job.kind}' but made no AI call on a fresh "
            "install; the sandbox gives it nothing to work on, so its spend is unverified")


def _judge_line(line: JobResult, runs: list[tuple[str, str, int, list[str]]]) -> None:
    """A shared line's rules. ``runs``: (phase, job, run, the notice item of
    each call) for every job run that used the line."""
    seen: dict[str, int] = {}
    for phase, job, run, items in runs:
        where = f"{job} run {run} ({phase})"
        if any(not i for i in items):
            line.findings.append(f"N1 per notice — {where}: a call that names no notice")
        distinct = len({i for i in items if i})
        if len(items) > MAX_CALLS_PER_NOTICE * max(distinct, 1):
            line.findings.append(
                f"N1 per notice — {where}: {len(items)} calls for {distinct} notice(s); "
                f"limit {MAX_CALLS_PER_NOTICE} each")
        if len(items) > MAX_CALLS_PER_RUN:
            line.findings.append(f"R3 per run — {where}: {len(items)} calls; limit {MAX_CALLS_PER_RUN}")
        if phase == "failing" and len(items) > MAX_CALLS_WHILE_FAILING:
            line.findings.append(
                f"R4 failing — {where}: {len(items)} calls while the provider reports "
                f"'limit reached'; limit {MAX_CALLS_WHILE_FAILING}")
        if phase != "failing":
            for i in items:
                if i:
                    seen[i] = seen.get(i, 0) + 1
    again = sorted(i for i, n in seen.items() if n > MAX_CALLS_PER_NOTICE)
    if again:
        line.findings.append(
            f"N2 repeated — {len(again)} notice(s) cost more than {MAX_CALLS_PER_NOTICE} calls "
            f"over the check (most: {max(seen[i] for i in again)}); the same facts must "
            "reuse their words")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def run_spend_check(src: Path | None = None, *, keep: bool = False,
                    only: list[str] | None = None, log=print) -> SpendReport:
    """Run the whole check. ``src`` is the ``src`` dir of the tree under test
    (an export or a checkout); ``None`` uses the importable okuro."""
    t0 = time.monotonic()
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    # Absolute, always: the jobs run with cwd = the sandbox HOME, where a
    # relative PYTHONPATH resolves to nothing and Python silently imports the
    # INSTALLED okuro instead — the check then verifies the wrong tree and
    # reports it as the one asked for (measured 2026-10-09: `src` passed from
    # a worktree ran the main checkout's code).
    src = Path(src).resolve() if src is not None else None
    box = Path(tempfile.mkdtemp(prefix="okuro-spend-check-"))
    try:
        _write_fakes(box / "fakebin")
        _write_card_hook(box / "pyhook")
        (box / "mode").write_text("ok")
        (box / "home").mkdir()
        with _FakeEmbed() as embed:
            env = _sandbox_env(box, src, embed.url)
            log(f"sandbox {box}")
            _prepare_sandbox(env)
            if src is not None:
                where = _py(env, "import okuro; print(okuro.__file__)").stdout.strip()
                if not Path(where).resolve().is_relative_to(src):
                    raise RuntimeError(f"sandbox imports okuro from {where}, not from {src} — "
                                       "the check would verify the wrong tree")
                _HAS_RUN_TASK[env["PYTHONPATH"]] = (src / "okuro" / "daemon" / "run_task.py").exists()
            _seed_repo(box / "repo", env)
            _seed_inputs(env, "fresh", log)
            caps = _prove_daily_caps(env)
            log("  daily caps: " + ("hold" if not caps else "; ".join(caps)))
            tasks = [t for t in _list_tasks(env) if t["enabled"]]
            if only:
                tasks = [t for t in tasks if t["id"] in only]
            jobs = {t["id"]: JobResult(t["id"], t["kind"].lower().replace("kind_", ""),
                                       t["cron"], _fires_per_day(t["cron"])) for t in tasks}
            for t in tasks:
                if t["id"] in SKIP:
                    jobs[t["id"]].skipped = SKIP[t["id"]]
                jobs[t["id"]].no_spend = NO_SPEND_ON_STOCK.get(t["id"])

            lines = {name: JobResult(name, "shared", "", 0.0) for name in SHARED_LINES}
            line_runs: dict[str, list[tuple[str, str, int, list[str]]]] = {n: [] for n in lines}
            churned = 0
            plan = [("fresh", 1), ("quiet", 2), ("churn", 1), ("failing", 2)]
            for phase, runs in plan:
                if phase == "churn":
                    churned = _churn_repo(box / "repo", env)
                if phase == "failing":
                    _grow_repo(box / "repo", env)
                    _seed_inputs(env, "failing", log)
                (box / "mode").write_text("failing" if phase == "failing" else "ok")
                for t in tasks:
                    job = jobs[t["id"]]
                    if job.skipped:
                        continue
                    drain = phase == "fresh" and job.fires_per_day > 1
                    for r in range(FRESH_MAX_RUNS if drain else runs):
                        before = len(_read_calls(box))
                        _reset_ledger(env)
                        if t["id"] in _BEFORE_RUN:
                            _BEFORE_RUN[t["id"]](env)
                        status, tail = _run_job(env, box, t, phase, r)
                        time.sleep(0.3)  # let a just-exited child flush its log line
                        mine = [c for c in _read_calls(box)[before:]
                                if c.get("run") == f"{phase}:{t['id']}:{r}"]
                        mine, shared = _charge(mine, t["id"])
                        job.calls.setdefault(phase, []).append(len(mine))
                        job.exits.setdefault(phase, []).append(status)
                        for name, cs in shared.items():
                            lines[name].calls.setdefault(phase, []).append(len(cs))
                            if t["id"] not in lines[name].charged_from:
                                lines[name].charged_from.append(t["id"])
                            line_runs[name].append((phase, t["id"], r, [c.get("item") or ""
                                                                        for c in cs]))
                        log(f"  {phase:7} {t['id']:28} run {r}: {len(mine):4} calls  {status}"
                            + "".join(f"  (+{len(cs)} on {n})" for n, cs in shared.items()))
                        if drain and not mine:
                            break  # drained: quiet starts from here
            time.sleep(2)  # catch late spawns from detached work
            stray: list[str] = list(caps)
            for c in _read_calls(box):
                if not c.get("task"):
                    stray.append(f"R6 unknown — a {c['bin']} call no job can be named for: {c['argv'][:120]}")
                elif c.get("current") != c.get("run"):
                    stray.append(
                        f"R5 detached — {c['task']} made a {c['bin']} call after its run "
                        f"{c.get('run')} ended (running then: {c.get('current') or 'nothing'})")
            for job in jobs.values():
                _judge(job, churned)
            for name, line in lines.items():
                _judge_line(line, line_runs[name])
            used = [line for line in lines.values() if line.charged_from]
        report = SpendReport(str(src or "installed okuro"), started, list(jobs.values()) + used,
                             sorted(set(stray)), time.monotonic() - t0)
        (box / "report.json").write_text(json.dumps(report.to_json(), indent=2))
        return report
    finally:
        if not keep:
            shutil.rmtree(box, ignore_errors=True)


def render_report(rep: SpendReport) -> str:
    lines = [f"spend check — {rep.source} — {'PASS' if rep.passed else 'REFUSE'} "
             f"({len(rep.findings)} finding(s), {rep.seconds:.0f}s)", "",
             f"{'job':28} {'kind':8} {'/day':>6} {'fresh':>6} {'quiet':>6} {'churn':>6} {'fail':>6}"]
    for j in sorted(rep.jobs, key=lambda j: (-j.total('fresh') - j.total('quiet'), j.id)):
        if j.skipped:
            lines.append(f"{j.id:28} {'skip':8} {'':>6} — {j.skipped}")
            continue
        lines.append(f"{j.id:28} {j.kind or '-':8} {j.fires_per_day:6.0f} {j.total('fresh'):6} "
                     f"{j.worst('quiet'):6} {j.total('churn'):6} {j.worst('failing'):6}"
                     + ("   no spend on stock" if j.no_spend else "")
                     + (f"   for: {', '.join(j.charged_from)}" if j.charged_from else ""))
    exempt = [j for j in rep.jobs if j.no_spend]
    if exempt:
        lines += ["", "no spend on a stock install (run and judged; R7 'no fresh call' waived):"]
        lines += [f"  - {j.id}: {j.no_spend}" for j in exempt]
    if rep.findings:
        lines += ["", "findings:"] + [f"  - {f}" for f in rep.findings]
    return "\n".join(lines)


if __name__ == "__main__":  # python -m okuro.release.spend_check [src] [--only a,b] [--keep]
    argv = sys.argv[1:]
    only = None
    if "--only" in argv:
        i = argv.index("--only")
        only = argv[i + 1].split(",")
        del argv[i:i + 2]
    keep = "--keep" in argv
    argv = [a for a in argv if a != "--keep"]
    rep = run_spend_check(Path(argv[0]) if argv else None, keep=keep, only=only)
    print(render_report(rep))
    sys.exit(0 if rep.passed else 1)
