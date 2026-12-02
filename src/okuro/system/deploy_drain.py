# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: What `okuro service drain` does before a deploy restarts okuro-daemon and okuro-orchestrator — let background work finish, refresh the daemon's unit, then drain MCP calls (daemon /mcp + /mcp/relay, orchestrator /mcp/v1) within the one relay budget and name everything it abandons.
#          List runs (make_set units) and Studio flow runs (studio_flow units) are PAUSED first and resumed after the restart (owner 2026-11-04: a deploy is safe for runs); Make jobs are read from every isolation's store too.
#          A Make job still running when the settle cap passes holds the restart until it ends — a deploy never stops one (owner 2026-11-25).
# index: class Busy | class DrainOutcome | class HttpProbes | DEPLOY_REFRESHED_UNITS | MAKE_KIND | MAKE_WAIT_SAY_S | def refresh_deploy_units | class ListRuns | def lift_drain | def run_drain
# AGENT_HEADER_END -->
"""The deploy drain, in two phases.

1. SETTLE — the services keep serving. Wait, up to ``max_wait`` (the deploy
   hook's 600 s), for work that runs for minutes and that new requests need
   not be held for: Make jobs, the orchestrator's background tasks (a repo
   sync: todo a0eab11b) and prism jobs, the daemon's MCP background jobs.
   A MAKE JOB IS NOT CAPPED (owner 2026-11-25: "a deploy waits for your
   private Make jobs instead of stopping them after 600 s"). While one still
   runs past ``max_wait`` the settle goes on — the restart waits for it, the
   log says so (again every :data:`MAKE_WAIT_SAY_S`) and names how to restart
   anyway. Before, the cap passed and the restart stopped every Make job left:
   an isolation's never runs again on its own (2026-11-05: 10 jobs,
   2026-11-18: 4, 2026-11-21: 4).

2. DRAIN — the daemon answers new MCP calls 503 (``POST /drain``; the shim
   holds and resends them) and so does okuro-orchestrator on /mcp/v1, every
   orchestrator subagent's endpoint (``POST /api/service/drain``), while
   calls already in a handler finish. At most
   ``drain_max`` = :data:`okuro.mcp.relay_budget.DRAIN_MAX_S`, the budget the
   shim's hold window is derived from — the 503 window can never outlast the
   shim's patience plus the restart.

Between the two, :func:`refresh_deploy_units` brings okuro-daemon's installed
systemd unit up to the shipped spec (Restart=always), so the restart that
follows runs under it — and it costs the 503 window nothing.

Whatever is still running at the end is ABANDONED and named, one line each, in
the deploy log. The drain never blocks a deploy for good: it returns, and the
hook restarts — after the last Make job, or at once when the drain is stopped
(the hook then restarts as it always did on a failed drain).

A daemon from before this package has no ``/drain`` (HTTP 404): phase 2 says
so and steps aside, which is exactly the old behaviour — the first deploy of
this code runs the new drain against the old daemon.
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from okuro.mcp.relay_budget import DRAIN_MAX_S, HOLD_S

#: Units the deploy drain re-renders before the restart. The daemon only: its
#: installed unit drifted to Restart=on-failure (measured 2026-10-19). The
#: orchestrator's drifted further (ExecStart api.main, not api.serve) — that
#: is the owner's call, not a silent side effect of a deploy.
DEPLOY_REFRESHED_UNITS: tuple[str, ...] = ("okuro-daemon",)

#: The one kind of work the settle cap never cuts: past ``max_wait`` a Make
#: job still running holds the restart until it ends (owner 2026-11-25).
MAKE_KIND = "make job"
#: While the restart waits for Make jobs past the cap, the drain says so at
#: least this often — the deploy log keeps moving, so main_watch (which reads
#: a deploy log silent for DEPLOY_STALE_S, 45 min, as a killed deploy) keeps
#: waiting for this deploy instead of testing code that is not live yet.
MAKE_WAIT_SAY_S = 300.0

#: The daemon's drain control endpoint (okuro.mcp.http_server.DRAIN_PATH).
DRAIN_PATH = "/drain"
#: okuro-orchestrator's (okuro.orchestrator.api.main.DRAIN_CONTROL_PATH):
#: it serves /mcp/v1, every orchestrator subagent's MCP endpoint.
ORCHESTRATOR_DRAIN_PATH = "/api/service/drain"
#: The keyring entry of the orchestrator's API bearer.
API_TOKEN_KEY = "okuro/api_token"
#: The bearer token file under the okuro home (http_server.TOKEN_PATH.name).
TOKEN_FILE = "mcp_http_token"


@dataclass(frozen=True)
class Busy:
    """One piece of work a restart would kill."""

    kind: str
    name: str
    running_s: Optional[float] = None
    where: str = ""

    def line(self) -> str:
        where = f" via {self.where}" if self.where else ""
        took = f" (running {self.running_s:.1f} s)" if self.running_s is not None else ""
        return f"{self.kind} {self.name}{where}{took}"


@dataclass
class DrainOutcome:
    settled_s: float = 0.0
    drained_s: float = 0.0
    daemon_drained: bool = False
    orchestrator_drained: bool = False
    abandoned: list[Busy] = field(default_factory=list)


class HttpProbes:
    """The two services' /health and the daemon's /drain, over loopback."""

    def __init__(self, daemon_url: Optional[str], token_path: Optional[Path],
                 orchestrator_url: Optional[str], timeout: float = 2.0) -> None:
        self.daemon_url = daemon_url.rstrip("/") if daemon_url else None
        self.token_path = token_path
        self.orchestrator_url = orchestrator_url.rstrip("/") if orchestrator_url else None
        self.timeout = timeout

    @classmethod
    def for_this_install(cls) -> "HttpProbes":
        """This install's ports and token — read-only, never allocates a port."""
        from okuro.db.engine import okuro_home
        from okuro.system.port_registry import mcp_http_port, orchestrator_port

        port = mcp_http_port()
        return cls(
            daemon_url=f"http://127.0.0.1:{port}" if port else None,
            token_path=okuro_home() / TOKEN_FILE,
            orchestrator_url=f"http://127.0.0.1:{orchestrator_port()}",
        )

    def _get(self, url: Optional[str]) -> Optional[dict]:
        if not url:
            return None
        import httpx

        try:
            body = httpx.get(url, timeout=self.timeout, trust_env=False).json()
        except Exception:  # noqa: BLE001 — down, starting, or not JSON: unknown
            return None
        return body if isinstance(body, dict) else None

    def daemon_health(self) -> Optional[dict]:
        return self._get(self.daemon_url and self.daemon_url + "/health")

    def orchestrator_health(self) -> Optional[dict]:
        # /api/health, never /health: the SPA answers that one with index.html.
        return self._get(self.orchestrator_url and self.orchestrator_url + "/api/health")

    def begin_daemon_drain(self) -> tuple[bool, str]:
        """POST /drain. ``(True, "")`` when the daemon now refuses new calls."""
        if not self.daemon_url:
            return False, "no daemon port configured (the daemon never booted here)"
        import httpx

        try:
            token = self.token_path.read_text().strip() if self.token_path else ""
        except OSError as exc:
            return False, f"cannot read the daemon token ({type(exc).__name__})"
        try:
            resp = httpx.post(self.daemon_url + DRAIN_PATH, timeout=self.timeout,
                              trust_env=False, headers={"authorization": f"Bearer {token}"})
        except Exception as exc:  # noqa: BLE001
            return False, f"daemon unreachable ({type(exc).__name__})"
        if resp.status_code == 404:
            return False, "the daemon has no /drain endpoint (HTTP 404) — it predates the drain"
        if resp.status_code != 200:
            return False, f"the daemon refused the drain (HTTP {resp.status_code})"
        return True, ""

    def end_daemon_drain(self) -> tuple[bool, str]:
        """DELETE /drain: the daemon serves MCP calls again."""
        if not self.daemon_url:
            return False, "no daemon port configured"
        import httpx

        try:
            token = self.token_path.read_text().strip() if self.token_path else ""
            resp = httpx.delete(self.daemon_url + DRAIN_PATH, timeout=self.timeout,
                                trust_env=False, headers={"authorization": f"Bearer {token}"})
        except Exception as exc:  # noqa: BLE001
            return False, f"daemon unreachable ({type(exc).__name__})"
        return (resp.status_code == 200), f"HTTP {resp.status_code}"

    def end_orchestrator_drain(self) -> tuple[bool, str]:
        """DELETE /api/service/drain: /mcp/v1 calls and chat turns again."""
        if not self.orchestrator_url:
            return False, "no orchestrator port configured"
        import httpx

        try:
            from okuro.keyring.storage import KeyringStorage

            token = KeyringStorage().get_key(API_TOKEN_KEY) or ""
            resp = httpx.delete(self.orchestrator_url + ORCHESTRATOR_DRAIN_PATH,
                                timeout=self.timeout, trust_env=False,
                                headers={"authorization": f"Bearer {token}"})
        except Exception as exc:  # noqa: BLE001
            return False, f"orchestrator unreachable ({type(exc).__name__})"
        return (resp.status_code == 200), f"HTTP {resp.status_code}"

    def begin_orchestrator_drain(self) -> tuple[bool, str]:
        """POST /api/service/drain. ``(True, "")`` when okuro-orchestrator now
        refuses new /mcp/v1 calls — every orchestrator subagent's endpoint."""
        if not self.orchestrator_url:
            return False, "no orchestrator port configured"
        import httpx

        try:
            from okuro.keyring.storage import KeyringStorage

            token = KeyringStorage().get_key(API_TOKEN_KEY) or ""
        except Exception as exc:  # noqa: BLE001 — locked or unreadable keyring
            return False, f"cannot read the API token ({type(exc).__name__})"
        try:
            resp = httpx.post(self.orchestrator_url + ORCHESTRATOR_DRAIN_PATH,
                              timeout=self.timeout, trust_env=False,
                              headers={"authorization": f"Bearer {token}"})
        except Exception as exc:  # noqa: BLE001
            return False, f"orchestrator unreachable ({type(exc).__name__})"
        if resp.status_code in (404, 405):
            return False, (f"the orchestrator has no drain endpoint (HTTP {resp.status_code}) "
                           "— it predates it")
        if resp.status_code != 200:
            return False, f"the orchestrator refused the drain (HTTP {resp.status_code})"
        return True, ""


def refresh_deploy_units() -> list[str]:
    """Re-render :data:`DEPLOY_REFRESHED_UNITS` the way okuro installs units.

    Never raises and never (re)starts anything: a failed refresh is reported
    and the deploy goes on under the old unit.
    """
    from okuro.system.install import refresh_installed_unit

    lines = []
    for name in DEPLOY_REFRESHED_UNITS:
        try:
            result = refresh_installed_unit(name)
        except Exception as exc:  # noqa: BLE001
            lines.append(f"unit {name}: refresh FAILED ({type(exc).__name__}: {exc}) — "
                         "the restart uses the installed unit as it is")
            continue
        status = result["status"]
        reason = f" — {result['reason']}" if result.get("reason") else ""
        lines.append(f"unit {name}: {status}{reason}")
        lines += [f"  {d}" for d in result.get("diff") or []]
    return lines


def _make_jobs() -> list[dict]:
    """Make jobs a restart would kill: okuro's store AND every isolation's (an
    isolated Make lives in the isolation's store — measured 2026-11-04: the drain never saw
    one, and the restart settled it as stopped)."""
    from okuro.media.make import running_elsewhere

    out = list(running_elsewhere())
    try:
        from okuro.extensions import isolations
        from okuro.extensions.isolation import queue_types

        store_type = queue_types()[0]
        for iso in isolations():
            out += [{**j, "where": iso.name} for j in running_elsewhere(store_type(iso))]
    except Exception:  # noqa: BLE001 — an unreadable isolation store: okuro's jobs still count
        pass
    return out


class ListRuns:
    """The list runs a deploy pauses (owner 2026-11-04, measured 2026-11-04
    01:17: a 225-picture red list run lost its write pass to an auto-deploy —
    the drain waited only for MCP calls and in-process work, never for a
    make_set unit). :meth:`pause` puts every run whose job runs NOW on an
    update hold — its job takes no new row, the one being made finishes, the
    job ends (media/prompt_sets/run.pause_for_update) — in okuro's store and
    every isolation's; :meth:`going` names the ones whose job still runs.
    After the restart the API takes them up (run.resume_after_update; inside
    an isolation only while it is open, else they show Stopped — Resume)."""

    def __init__(self) -> None:
        self.paused: list[tuple[Optional[object], str]] = []
        #: Studio flow runs paused the same way (media/studio_runs.pause_for_update:
        #: hold update — the step in Make finishes, the job hands the run back)
        self.flows: list[tuple[Optional[object], str]] = []

    @staticmethod
    def _scopes():
        yield None
        try:
            from okuro.extensions import isolations

            yield from isolations()
        except Exception:  # noqa: BLE001 — no extension seam: okuro's store only
            return

    @staticmethod
    def _in(iso):
        import contextlib

        if iso is None:
            return contextlib.nullcontext()
        from okuro.extensions.isolation import entered

        return entered(iso)

    def pause(self) -> list[Busy]:
        from okuro.media import studio_runs as FLOWS
        from okuro.media.prompt_sets import run as RUNS

        for iso in self._scopes():
            try:
                with self._in(iso):
                    self.paused += [(iso, rid) for rid in RUNS.pause_for_update()]
            except Exception:  # noqa: BLE001 — a store that cannot be read is not paused
                pass
            try:
                with self._in(iso):
                    self.flows += [(iso, rid) for rid in FLOWS.pause_for_update()]
            except Exception:  # noqa: BLE001
                continue
        return self.going()

    def going(self) -> list[Busy]:
        from okuro.media.prompt_sets import run as RUNS

        out = []
        for iso, rid in self.paused:
            try:
                with self._in(iso):
                    run = RUNS.get_run(rid)
                    live = run is not None and RUNS.unit_running(RUNS.job_row(run.get("job_id")))
            except Exception:  # noqa: BLE001
                live = False
            if live:
                out.append(Busy("list run", rid[:8], where=getattr(iso, "name", "") or ""))
        from okuro.media import studio_runs as FLOWS

        for iso, rid in self.flows:
            try:
                with self._in(iso):
                    run = FLOWS.get_run(rid)
                    live = run is not None and FLOWS.unit_running(FLOWS._job_row(run.get("job_id")))
            except Exception:  # noqa: BLE001
                live = False
            if live:
                out.append(Busy("flow run", rid[:8], where=getattr(iso, "name", "") or ""))
        return out


def _from_health(health: Optional[dict], key: str, kind: str, where: str = "") -> list[Busy]:
    out = []
    for item in (health or {}).get(key) or []:
        if isinstance(item, dict) and item.get("name"):
            out.append(Busy(kind, str(item["name"]), item.get("running_s"),
                            where or str(item.get("mount") or "")))
    return out


def lift_drain(*, daemon: bool = True, orchestrator: bool = True,
               probes: Optional[HttpProbes] = None,
               say: Callable[[str], None] = print) -> list[str]:
    """End a drain no restart will end — a deploy that was BLOCKED (the schema
    gate) or superseded after it drained. Without this the services refuse
    calls (503) until relay_budget.HOLD_S lifts the drain on its own. Returns
    the services lifted."""
    probes = probes or HttpProbes.for_this_install()
    lifted = []
    for name, wanted, end in (("okuro-daemon", daemon, probes.end_daemon_drain),
                              ("okuro-orchestrator", orchestrator, probes.end_orchestrator_drain)):
        if not wanted:
            continue
        ok, why = end()
        say(f"drain: {name} serving again (drain lifted)" if ok
            else f"drain: {name} drain NOT lifted ({why}) — it lifts itself after "
                 f"{HOLD_S:g} s")
        if ok:
            lifted.append(name)
    return lifted


def run_drain(
    max_wait: float,
    *,
    drain_max: float = DRAIN_MAX_S,
    probes: Optional[HttpProbes] = None,
    make_jobs: Optional[Callable[[], list[dict]]] = None,
    refresh_units: Optional[Callable[[], list[str]]] = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    say: Callable[[str], None] = print,
    settle_poll: float = 1.0,
    drain_poll: float = 0.25,
    runs: Optional[ListRuns] = None,
    drain_daemon: bool = True,
    drain_orchestrator: bool = True,
) -> DrainOutcome:
    """Settle, refresh the daemon unit, drain — then name what is abandoned.
    List runs whose job runs are PAUSED first (``runs``, :class:`ListRuns`):
    each finishes the row it is making, and the settle waits for that.

    ``drain_daemon=False``: this deploy leaves okuro-daemon running
    (okuro.system.restart_reach) — its work is not waited for, its unit not
    refreshed, its MCP calls never refused. ``drain_orchestrator=False``: the
    same for okuro-orchestrator's /mcp/v1 calls and chat turns."""
    probes = probes or HttpProbes.for_this_install()
    make_jobs = make_jobs or _make_jobs
    refresh_units = refresh_units or refresh_deploy_units
    runs = runs if runs is not None else ListRuns()
    outcome = DrainOutcome()

    def make() -> list[Busy]:
        try:
            return [Busy(MAKE_KIND, str(j["id"]), where=str(j.get("where") or ""))
                    for j in make_jobs()]
        except Exception as exc:  # noqa: BLE001 — a drain never blocks a deploy
            say(f"drain: Make jobs unreadable ({type(exc).__name__}) — not waited for")
            return []

    def list_runs() -> list[Busy]:
        try:
            return runs.going()
        except Exception as exc:  # noqa: BLE001
            say(f"drain: list runs unreadable ({type(exc).__name__}) — not waited for")
            return []

    # ── 0. PAUSE the list runs: no new row starts, the one being made finishes ─
    try:
        runs.pause()
    except Exception as exc:  # noqa: BLE001 — a drain never blocks a deploy
        say(f"drain: list runs not paused ({type(exc).__name__}: {exc})")
    if runs.paused:
        say(f"drain: {len(runs.paused)} list run(s) paused for the update — each finishes the "
            "picture it is making; they go on after the restart (inside an isolation only "
            "while it is open, else Stopped — Resume)")
    if getattr(runs, "flows", None):
        say(f"drain: {len(runs.flows)} Studio flow run(s) paused for the update — each "
            "finishes the step it is making; they go on after the restart (inside an "
            "isolation only while it is open, else they wait for you)")

    def chat_turns(health: Optional[dict]) -> list[Busy]:
        # Replies being streamed by an agent process that is a child of the
        # orchestrator (/api/chat, chat-panel sessions): a restart cuts them
        # mid-sentence (todo ad3116a6). A count — /api/health names nobody.
        try:
            n = int((health or {}).get("chat_turns_in_flight") or 0)
        except (TypeError, ValueError):
            n = 0
        return [Busy("chat turn", f"({n} streaming)")] if n > 0 else []

    def orchestrator() -> list[Busy]:
        health = probes.orchestrator_health()
        return (_from_health(health, "background_in_flight", "orchestrator background",)
                + _from_health(health, "prism_jobs_running", "orchestrator prism job")
                # orchestrator subagents' job_start work runs in the orchestrator's own store (/mcp/v1)
                + _from_health(health, "mcp_jobs_running", "orchestrator mcp job")
                + _from_health(health, "studio_jobs_running", "orchestrator studio job")
                + chat_turns(health))

    def daemon_jobs(health: Optional[dict]) -> list[Busy]:
        return _from_health(health, "mcp_jobs_running", "daemon job")

    def orchestrator_calls(health: Optional[dict]) -> list[Busy]:
        # /mcp/v1 calls inside a handler of okuro-orchestrator
        return _from_health(health, "mcp_in_flight_calls", "orchestrator mcp call", "/mcp/v1")

    def daemon_calls(health: Optional[dict]) -> list[Busy]:
        return (_from_health(health, "mcp_in_flight_calls", "mcp call")
                + daemon_inference(health))

    def daemon_inference(health: Optional[dict]) -> list[Busy]:
        # a daemon that still hosts the local gateway: an answer being made
        return _from_health(health, "gateway_in_flight_requests", "gateway request")

    def settle_busy() -> list[Busy]:
        daemon = []
        if drain_daemon:
            health = probes.daemon_health()
            daemon = daemon_jobs(health) + daemon_inference(health)
        return make() + orchestrator() + daemon + list_runs()

    def makes(items: list[Busy]) -> list[Busy]:
        return [b for b in items if b.kind == MAKE_KIND]

    # ── 1. SETTLE: services keep serving ─────────────────────────────────────
    # Up to max_wait for everything; past it, only a Make job holds the
    # restart — for as long as one runs (owner 2026-11-25). Without a Make job
    # this is the loop it always was: the cap passes, the rest is named below.
    t0 = clock()
    busy = settle_busy()
    if busy:
        say(f"drain: waiting up to {max_wait:g} s for {len(busy)} background job(s)"
            + (" — Make jobs for as long as they run" if makes(busy) else "") + ": "
            + "; ".join(b.line() for b in busy))
    held_at: Optional[float] = None      # when the cap passed with a Make job running
    said_at = 0.0
    while busy:
        if clock() - t0 >= max_wait:
            running = makes(busy)
            if not running:
                break
            if held_at is None:
                held_at = said_at = clock()
                say(f"drain: {len(running)} Make job(s) still running after "
                    f"{round(held_at - t0, 1):g} s — the restart WAITS for them (a deploy "
                    "never stops a Make job): " + "; ".join(b.line() for b in running)
                    + f" — to restart now anyway, stop this drain: kill {os.getpid()}")
            elif clock() - said_at >= MAKE_WAIT_SAY_S:
                said_at = clock()
                say(f"drain: still waiting for {len(running)} Make job(s) after "
                    f"{round(said_at - t0):g} s: " + "; ".join(b.line() for b in running))
        sleep(settle_poll)
        busy = settle_busy()
    outcome.settled_s = round(clock() - t0, 1)
    if held_at is not None:
        say(f"drain: Make jobs done after {outcome.settled_s:g} s (held the restart "
            f"{round(clock() - held_at, 1):g} s) — the deploy goes on")
    if busy:
        say(f"drain: {len(busy)} background job(s) still running after "
            f"{outcome.settled_s:g} s — going on: " + "; ".join(b.line() for b in busy))
    else:
        say(f"drain: background work settled in {outcome.settled_s:g} s")

    # ── unit refresh: before the 503 window, so it costs that window nothing ─
    # (the daemon's unit only: a deploy that does not restart it leaves it be)
    try:
        for line in (refresh_units() if drain_daemon else []):
            say(f"drain: {line}")
    except Exception as exc:  # noqa: BLE001
        say(f"drain: unit refresh FAILED ({type(exc).__name__}: {exc})")

    # ── 2. DRAIN: both MCP servers refuse new calls; in-flight ones finish ───
    # okuro-orchestrator serves /mcp/v1 to every orchestrator subagent; it
    # had no drain, so a restart cut its long calls (todo 72f9dc4c). A probe
    # set without the orchestrator half (an older caller) drains the daemon.
    t1 = clock()
    if drain_daemon:
        begun, why = probes.begin_daemon_drain()
    else:
        begun, why = False, ""
        say("drain: okuro-daemon is not restarted by this deploy — its MCP calls are "
            "not drained")
    outcome.daemon_drained = begun
    begin_orch = getattr(probes, "begin_orchestrator_drain", None) if drain_orchestrator else None
    orch_begun, orch_why = begin_orch() if begin_orch else (False, "")
    outcome.orchestrator_drained = orch_begun

    def pending_now() -> list[Busy]:
        out: list[Busy] = []
        if begun:
            health = probes.daemon_health()
            out += daemon_calls(health) + daemon_jobs(health)
        if orch_begun:
            # New chat turns are refused now too (okuro.mcp.drain.refusing);
            # the ones already streaming finish within the same budget.
            health = probes.orchestrator_health()
            out += orchestrator_calls(health) + chat_turns(health)
        return out

    if begun or orch_begun:
        pending = pending_now()
        which = " and ".join(n for n, b in (("daemon", begun), ("orchestrator /mcp/v1", orch_begun)) if b)
        say(f"drain: {which} refusing new MCP calls (503 + Retry-After) — "
            f"{len(pending)} in flight" + (": " + "; ".join(b.line() for b in pending)
                                          if pending else ""))
        while pending and clock() - t1 < drain_max:
            # Never sleep past the cap: the 503 window is the shim's budget.
            sleep(min(drain_poll, max(0.0, drain_max - (clock() - t1))))
            pending = pending_now()
    if drain_daemon and not begun:
        say(f"drain: daemon not drained — {why}; restarting it as before")
    if begin_orch and not orch_begun:
        say(f"drain: orchestrator /mcp/v1 not drained — {orch_why}; restarting it as before")
    outcome.drained_s = round(clock() - t1, 1)

    # ── what the restart will kill, by name ──────────────────────────────────
    health = probes.daemon_health() if begun else None
    outcome.abandoned = (daemon_calls(health) + daemon_jobs(health)
                         + (orchestrator_calls(probes.orchestrator_health()) if orch_begun else [])
                         + orchestrator() + make() + list_runs())
    notes = {MAKE_KIND: " — re-run after the restart (inside an isolation: stopped, "
                        "make it again)",
             "list run": " — it takes no new row; it goes on after the restart",
             "gateway request": " — the daemon's graceful stop lets it finish "
                                "(okuro.daemon GRACEFUL_STOP_S); it is cut only past that",
             "flow run": " — it takes no new step; it goes on after the restart",
             "orchestrator mcp call": " — cut by the restart; its subagent gets an error and "
                                      "can call again",
             "chat turn": " — the reply is cut by the restart; send the message again",
             "orchestrator studio job": " — cut by the restart; start it again",
             "orchestrator mcp job": " — its record survives: a job safe to repeat is started again "
                                     "on its next job_status, any other is reported interrupted with "
                                     "its retry call",
             "daemon job": " — its record survives: a job safe to repeat is started again on its next "
                           "job_status, any other is reported interrupted with its retry call"}
    for b in outcome.abandoned:
        say(f"drain: ABANDONED {b.line()}{notes.get(b.kind, '')}")
    total = round(clock() - t0, 1)
    if outcome.abandoned:
        say(f"drain: done in {total:g} s — {len(outcome.abandoned)} abandoned "
            "(named above); restarting anyway")
    else:
        say(f"drain: done in {total:g} s (MCP drain {outcome.drained_s:g} s) — "
            "nothing in flight, safe to restart")
    return outcome


__all__ = ["Busy", "DrainOutcome", "HttpProbes", "DEPLOY_REFRESHED_UNITS", "ListRuns",
           "MAKE_KIND", "MAKE_WAIT_SAY_S", "lift_drain", "refresh_deploy_units", "run_drain"]
