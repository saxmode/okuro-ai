# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Daemon task registry — built-in tasks + user overrides from config.yaml.
# index: imports | kinds+tiers | class DaemonTask | def load_user_overrides
#   | WITHHELD_TASK_IDS | def get_all_tasks
# AGENT_HEADER_END -->
"""Daemon task registry — built-in tasks + user overrides from config.yaml."""

from __future__ import annotations

import copy
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import yaml
from okuro.db.engine import okuro_home

log = logging.getLogger(__name__)

CONFIG_PATH = okuro_home() / "daemon" / "config.yaml"

# --- Execution kind ---------------------------------------------------------
# What a task actually DOES when it fires. Before this existed the only signal
# was the `handler` import path plus whatever the description happened to claim
# in prose — and prose drifts: media-recurring advertised "no LLM agent" while
# making two model calls per job. Declare it, then let the drift alarm verify
# the declaration against what the bridge actually observed.
KIND_SCRIPT = "script"              # deterministic Python/SQL/git, no inference
KIND_LLM = "llm"                    # always calls a model
KIND_MIXED = "mixed"                # deterministic; calls a model conditionally
KIND_ORCHESTRATOR = "orchestrator"  # spawns an engine, which picks its own models
KINDS = frozenset({KIND_SCRIPT, KIND_LLM, KIND_MIXED, KIND_ORCHESTRATOR})

# Tier vocabulary as resolved by okuro.bridge (bridge/providers.py). NOT the
# orchestrator's tier_map, which spells the top tier `strategic` — the API layer
# normalizes that to `quality` for display. Empty means "no direct model call"
# (script/orchestrator kinds).
TIER_FAST = "fast"          # claude: haiku
TIER_STANDARD = "standard"  # claude: sonnet
TIER_QUALITY = "quality"    # claude: opus / codex: reasoning_effort=high
TIERS = frozenset({TIER_FAST, TIER_STANDARD, TIER_QUALITY, ""})


@dataclass
class DaemonTask:
    """A recurring task the daemon scheduler can execute."""

    id: str
    description: str
    cron: str  # croniter-compatible expression
    handler: str  # "okuro.module.sub:function"
    enabled: bool = True
    run_on_startup: bool = False
    # Enforced by the scheduler: a run still going after this many seconds is
    # killed (its whole process group) and recorded as status "timeout".
    timeout_seconds: int = 300
    # Run the handler on a scheduler thread instead of in a child process. ONLY
    # for a handler whose answer is about the daemon process itself — a child
    # would answer about the child. Python cannot kill a thread, so for these
    # the timeout is an exception raised into the handler at its next bytecode;
    # a handler blocked inside a C call sees it only once that call returns.
    in_process: bool = False
    # --- Execution classification (declared; verified by the drift alarm) ---
    kind: str = KIND_SCRIPT
    tier: str = ""      # bridge tier for kind in (llm, mixed); "" otherwise
    embeds: bool = False  # hits the embedding model — a separate axis from tier


BUILTIN_TASKS: list[DaemonTask] = [
    # Pixel facts (assets/picture_facts) of pictures stored before they were
    # read at registration: one bounded pass per run, never inside a request
    # (review a33c82d6 S3: a Made listing must open no file). Silent when done.
    DaemonTask(
        id="picture-facts",
        description="Read the pixel facts of stored pictures that have none yet (a two-tone picture fits a mask port). Silent when every picture has them.",
        cron="*/10 * * * *",
        handler="okuro.assets.picture_facts:backfill_task",
        timeout_seconds=300,
    ),
    DaemonTask(
        id="reminders",
        description="Evaluate due reminders and fire cascade steps",
        cron="* * * * *",
        handler="okuro.sense.reminders.eval:main",
    ),
    # Alarm when the daemon's loaded code is behind HEAD. A long-lived process
    # freezes its modules at boot, so committed fixes silently miss it until a
    # restart — the failure that hid the memory-metric fix from the daemon for
    # hours (Fable audit G1). run_on_startup so a boot that is already stale
    # says so immediately; silent when in sync.
    DaemonTask(
        id="code-drift-alarm",
        description="Warn when the daemon is running code behind HEAD (restart to deploy). Silent when in sync.",
        cron="*/30 * * * *",
        handler="okuro.daemon._handlers:code_drift_alarm",
        run_on_startup=True,
        timeout_seconds=30,
        # It compares the code THIS process loaded at boot with HEAD. In a
        # fresh child the loaded code is always HEAD, so it would never fire.
        in_process=True,
    ),
    # The verify half of declare-then-verify: code-drift-alarm's sibling, for
    # the registry's own kind/tier claims. Cheap (reads one append-only JSONL),
    # silent when every task matches its declaration. Not run_on_startup — a
    # fresh boot has observed nothing yet, so it would only ever be silent.
    DaemonTask(
        id="kind-drift-alarm",
        description="Warn when a daemon task ran a model its declared kind/tier says it shouldn't. Silent when declarations match reality.",
        cron="17 * * * *",
        handler="okuro.daemon._handlers:kind_drift_alarm",
        # Was 60. Measured 2026-10-04/05: 23 runs, 29 s rising to 83 s (the
        # JSONL it reads is not rotated), 9 of them over 60 — harmless while
        # the timeout was not enforced, killed on every run once it is.
        timeout_seconds=300,
    ),
    # The full test suite, on a clock. It gated the DEPLOY for one day
    # (2026-08-10) and was moved off that trigger the same day: it charged every
    # merge ~14 minutes before the services would run the code that was merged
    # in order to be used. pre-push now blocks on it, and this covers the gap
    # pre-push leaves — pushes are rare here, so without a clock a regression
    # could sit unseen for days. 04:00 so the CPU burn never lands mid-work.
    # Silent when green or when only the known baseline fails.
    # DISABLED by the owner 2026-10-27: "the full suite must only run, before
    # push." Kept registered so its handler and records stay readable.
    DaemonTask(
        id="full-suite",
        description="Run the full test suite and warn when it fails beyond its known baseline. Silent when green.",
        cron="0 4 * * *",
        handler="okuro.daemon._handlers:full_suite",
        enabled=False,
        timeout_seconds=3600,
    ),
    # The browser gates (tests/web/*_live.py), split out of full-suite
    # 2026-09-24 and run under xvfb-run. Measured under xvfb: 1264 s; the
    # timeout is ~1.9x that. Starts when full-suite's worst case ends, so the
    # two never contend for CPU — these gates assert on frame timing.
    # DISABLED with full-suite (owner 2026-10-27): the browser gates are the
    # full suite's second pass, which runs before a push only.
    DaemonTask(
        id="browser-gates",
        description="Run the browser gates (tests/web/*_live.py) under xvfb-run and warn when they fail beyond the baseline.",
        cron="0 5 * * *",
        handler="okuro.daemon._handlers:browser_gates",
        enabled=False,
        timeout_seconds=2400,
    ),
    # Watch after merge (owner ruling ccce091e, 2026-10-14; narrowed
    # 2026-10-27): a cheap look at main's head; on a new one it starts a
    # DETACHED run (transient systemd unit — a deploy restarts this daemon) of
    # ONLY the tests directly affected by the merges since the last watched
    # head, diffs it against the stored main-failure list and alerts each new
    # red (bell + todo). Never the full suite: that runs before a push only.
    DaemonTask(
        id="watch-after-merge",
        description="Notice a new okuro main head and run the tests directly affected by its merges; bell + todo per new red.",
        cron="*/2 * * * *",
        handler="okuro.daemon._handlers:watch_after_merge",
        timeout_seconds=60,
    ),
    # MCP registration is the one agent-facing surface with no reconciler — the
    # daemon's refresh re-runs instructions + hooks but never re-writes MCP
    # configs. This is the push side of registration_status: it warns when a
    # written entry drifts from what canon writes, or when the ~/.mcp.json
    # shadow (the every-session-disconnect cause) is present. Report-only —
    # never rewrites a user config from a background job. run_on_startup so a
    # boot that is already drifted says so immediately; silent when in sync.
    DaemonTask(
        id="model-drift-alarm",
        description="Compare each provider CLI's served models against the configured tier->model tables; signal on drift",
        cron="30 4 * * 1",
        handler="okuro.bridge.model_drift:run_model_drift_alarm",
        timeout_seconds=900,
        # Probing a `validate`-style provider (claude has no list command)
        # costs one tiny inference call per candidate alias. That is a model
        # call, so this declares KIND_LLM even though the task itself does no
        # reasoning — the kind-drift alarm checks this declaration against
        # what the bridge actually observes.
        kind=KIND_LLM,
        tier=TIER_FAST,
    ),
    # Managed-repo status was on-demand only: a repo stayed 'ready' with a green
    # timestamp until someone pressed Sync, so a forge revoking access stayed
    # invisible until the next manual attempt (12 of 13 repos read 'ready' while
    # all were dead). Probes per CREDENTIAL, so the whole registry costs ~2
    # network calls. Marks only on explicit rejection, never on an unreachable
    # network. run_on_startup — a boot that is already locked out should say so.
    DaemonTask(
        id="repo-auth-alarm",
        description="Probe each managed-repo git credential; mark repos whose access a forge now rejects. Silent when every credential is healthy.",
        cron="*/15 * * * *",
        handler="okuro.daemon._handlers:repo_auth_alarm",
        run_on_startup=True,
        timeout_seconds=180,
    ),
    # The auth alarm proves a credential still works; it does NOT prove the INDEX
    # is current. Between 2026-07-13 and 2026-09-03 twelve repos stayed queryable
    # in cortex while locked out of their forge — every answer drawn from them was
    # seven weeks stale and read as authoritative. Syncing on a clock is what makes
    # "the index is current" true rather than hoped-for. 04:00 so a ~20 min ingest
    # never lands in a working hour.
    DaemonTask(
        id="managed-repo-sync",
        description="git pull + re-ingest every healthy managed repo so the cortex index does not silently serve stale code. Skips repos in error or mid-clone.",
        cron="0 4 * * *",
        handler="okuro.daemon._handlers:managed_repo_sync",
        run_on_startup=False,
        timeout_seconds=3600,
    ),
    DaemonTask(
        id="canon-drift-alarm",
        description="Warn when okuro's MCP registration drifted from what canon writes (stale entry or ~/.mcp.json shadow). Silent when in sync. Report-only.",
        cron="*/30 * * * *",
        handler="okuro.daemon._handlers:canon_drift_alarm",
        run_on_startup=True,
        timeout_seconds=30,
    ),
    DaemonTask(
        id="obsidian-sync",
        description="DEFERRED — Obsidian vault → thought DB. Superseded by notes-extract (okuro-notes is the native note surface). Already ingested obsidian thoughts are kept; only the live intake stopped. Re-enable via daemon config if a vault comes back.",
        cron="* * * * *",
        handler="okuro.sense.bridge.obsidian:sync_once",
        enabled=False,
    ),
    DaemonTask(
        id="note-vec-backfill",
        description="Embed note chunks that have no vector yet. Note saves embed off the request path, so a crash or a down okuro-embed can leave chunks unsearchable — this heals them. No-op when nothing is missing.",
        cron="*/10 * * * *",
        handler="okuro.notes.storage:backfill_missing_vectors",
        run_on_startup=True,
        timeout_seconds=300,
    ),
    DaemonTask(
        id="file-vec-backfill",
        description="Embed uploaded-file units that have no vector yet (okuro.files). Ingest embeds best-effort, so a down okuro-embed leaves units findable only by substring — this heals them. No-op when nothing is missing.",
        cron="*/10 * * * *",
        handler="okuro.files.store:backfill_missing_vectors",
        run_on_startup=True,
        timeout_seconds=300,
    ),
    DaemonTask(
        id="file-reread-failed",
        description="Read failed uploaded files once more when the reader that failed them has changed (code, library or environment — okuro.files.extract.reader_stamp). Capped per run (files.reread_cap), audio/video left to an explicit sync. No-op when no failed file has a newer reader.",
        cron="17 * * * *",
        handler="okuro.files.store:daemon_reread_failed",
        timeout_seconds=1800,
    ),
    DaemonTask(
        id="scheduler",
        description="Trigger overdue recurring orchestrator tasks",
        cron="*/5 * * * *",
        handler="okuro.orchestrator.scheduler:main",
        kind=KIND_ORCHESTRATOR,
    ),
    # Give the bundled SearXNG the manners the local text engines already
    # have. It is started on demand by web_search and, before this task, only
    # ever stopped by hand — ~90 MB RSS and a listening socket held until
    # someone remembered. The tick stops it once no search has been served for
    # the idle window (OKURO_SEARXNG_IDLE_STOP_S / web_search.searxng.
    # idle_stop_min / 30 min, 0 = off) and does nothing else: the unit stays
    # installed and still starts on demand, and `enable` is never touched, so
    # boot behaviour is unchanged. Not installed, not running, or inside the
    # window: returns immediately.
    DaemonTask(
        id="searxng-idle-stop",
        description="Stop the bundled SearXNG once no search has been served for the idle window (default 30 min). It still starts on demand. Silent when it is not installed or not running.",
        cron="* * * * *",
        handler="okuro.websearch.searxng:idle_stop_task",
        timeout_seconds=60,
    ),
    DaemonTask(
        id="engine-reconciler",
        description="Respawn engines for orphaned in-flight tasks (pending/active/planning with a dead engine) — heals tasks frozen by an update/restart that killed their engine process",
        cron="*/2 * * * *",
        handler="okuro.daemon._handlers:reconcile_orphaned_engines",
        run_on_startup=True,
        kind=KIND_ORCHESTRATOR,
    ),
    # Sibling of engine-reconciler for MODEL engines (that one heals
    # orchestrator task engines). A pull or adopt stamps an LLM bundle
    # `qualification.state = pending` and returns; this runs the activation —
    # start, smoke chat, tool round trip, VRAM + tok/s, stop — once a servable
    # GPU can admit it. Nothing pending, or no local GPU: returns at once.
    # mixed: the only model calls are to the engine it just started, locally.
    DaemonTask(
        id="local-model-activation",
        description="Activate downloaded local LLM bundles queued as pending (start, smoke-test chat + tools, measure, stop). Silent when nothing is pending.",
        cron="*/2 * * * *",
        handler="okuro.inference.activation:activation_task",
        run_on_startup=True,
        timeout_seconds=1800,
        kind=KIND_MIXED,
    ),
    # Audience vectors go stale WITHOUT anyone touching target_groups: a
    # company + role_class group derives its membership from affiliations, so
    # an affiliation edit silently changes who the audience is. Write-hooks on
    # the group cannot see that, hence a sweep. Cheap at the current scale
    # (single-digit groups); if that reaches the hundreds, replace this with
    # hooks on affiliation_add/_remove.
    DaemonTask(
        id="target-group-embeddings",
        description="Refresh target-group audience vectors (membership drifts via affiliations)",
        cron="*/30 * * * *",
        handler="okuro.peer.target_groups:reembed_all_groups",
        embeds=True,
    ),
    DaemonTask(
        id="maintenance",
        description="Memory decay, thought cleanup, telemetry aggregation",
        cron="0 3 * * 0",
        handler="okuro.sense.improvement:maintenance_task",
        kind=KIND_MIXED,   # fast-judge on <=5 sessions/run; deterministic otherwise
        tier=TIER_FAST,
        embeds=True,
    ),
    DaemonTask(
        id="model-suggestions",
        description="Daily model feeds: one HF query family per input→output mode (new + trending), the HF org watchlist, recent ComfyUI templates, Civitai base-model diff + Newest/Day, the HF model tree for quants that fit; gate each candidate, write the lineage relation and placement fit, derive the chains it unlocks, then ONE judgement per candidate (T1 new family, T2 new mode, T3 upgrade, T4 chains, T5 a quant that fits): immediate notice for T1/T2/large T3, the rest to the morning-brief digest, upgrades to Can get better. Logs one cost/health line per source",
        # Daily 06:45 — Discovery v2 D3 (requirement R2: daily, not weekly).
        # After the 03:30–06:30 GPU quiet window and after the 04:30 store
        # scan, so relations are judged against today's inventory. Its last
        # step is the one judgement (D5a), which also feeds Can get better.
        cron="45 6 * * *",
        handler="okuro.ai_models.suggest:suggestions_task",
        timeout_seconds=600,
        kind=KIND_LLM,
        tier=TIER_STANDARD,
    ),
    DaemonTask(
        id="model-digests",
        description="Model-card digests for the discovery page: per listed model (interesting first), fetch its model card; an LLM writes what it does well, its limits, what the card says about use and the facts it states (steps, sound, uncensored, size, output, timings), every line and fact quote-checked against the card — the bridge within the daily budget (30) for interesting rows, the LOCAL card reader (Write's local engine) past it and for every hidden row (never a cloud model); without a reader or on an LLM failure the card's own limitation / licence sections are kept verbatim",
        # Daily 08:15 — after the 06:45 discovery run judged today's rows, and
        # outside the 03:30–06:30 GPU quiet window (the bridge may run local).
        cron="15 8 * * *",
        handler="okuro.ai_models.digest:digests_task",
        timeout_seconds=3600,
        kind=KIND_LLM,
        tier=TIER_STANDARD,
    ),
    DaemonTask(
        id="model-descriptions",
        description="A description of every discovered model in its source's own words: the paragraph of its model card (or Civitai description) that says what it is, verbatim — no language model; one metadata request per new row, at most 400 a run",
        # Daily 08:45 — after the 06:45 discovery run listed today's rows.
        cron="45 8 * * *",
        handler="okuro.ai_models.describe:descriptions_task",
        timeout_seconds=1200,
        kind=KIND_SCRIPT,
    ),
    # Hot stores every day, cold stores on Monday — the handler decides which
    # by the store's configured tier, so the cadence does not need two tasks.
    # Identity mode runs for NEW units only: a unit's fingerprint does not
    # change, and re-reading terabytes weekly to confirm that would be the most
    # expensive no-op in the system. The LIVE dir-stat walk is on demand (the
    # inventory page and `okuro models inventory --refresh stat`), not here.
    # A host with no `ai_models.model_stores` convention makes this a no-op.
    DaemonTask(
        id="model-store-scan",
        description="Inventory every model store at unit granularity, daily and stat-only (hot, cold and read-only observe roots: HF cache, ComfyUI model dirs, docker model mounts; identity only for new or changed units; incomplete downloads flagged), re-derive the consumer map from code, parse lineage, compute the idle placement fit for new units, then reconcile the discovery list against what is on disk (content identity, both directions)",
        cron="30 4 * * *",  # 04:30; the daily discovery scan follows at 06:45
        handler="okuro.ai_models.store_scan:scan_task",
        timeout_seconds=1800,
        kind=KIND_SCRIPT,  # os.stat + sha256 of 2 MiB per unit, no model call
        # ONE task, not four. The consumer scan, the lineage parse and the
        # fit pass all run inside scan_task, in that order, after the store
        # walk. Each depends on the one before it: a consumer reference
        # resolves against model_units, lineage parses the units the walk just
        # added, and fit reads the params and quant lineage wrote. Separate
        # tasks could interleave in any order and would report freshly-arrived
        # models as dead refs, or place a model whose size is not parsed yet.
    ),
    # okuro-ai-abilities B10: "Let okuro remove engines unused for 90 days.
    # You can get them back." A no-op unless the user turned the setting on
    # (default OFF, stored beside the engines). It removes only what the remove
    # path would: okuro's own copies and downloads no other tool uses.
    DaemonTask(
        id="engine-auto-remove",
        description="Remove engines unused for 90 days, only when the user turned that on (Abilities tab); they stay listed as Can add again",
        cron="10 7 * * *",
        handler="okuro.ai_models.space:auto_remove_task",
        timeout_seconds=600,
        kind=KIND_SCRIPT,
    ),
    # "<Ability> can get better" (okuro-ai-abilities p6). Its weekly scan task
    # (ability-upgrades-scan, Monday 07:20) is RETIRED by Discovery v2 D5a:
    # the one judgement at the end of model-suggestions decides upgrades (T3)
    # daily and refreshes the offers; this task only serves them.
    # Daily: offers ignored for 14 days fade (a pre-test download is deleted),
    # and — only when the user turned pre-tests on — one quiet pre-test step.
    DaemonTask(
        id="ability-upgrades",
        description="Serve the Can-get-better offers the daily discovery judgement filed (T3 upgrades): fade offers ignored for 14 days (deleting a pre-test download); run one quiet pre-test only when pre-tests are turned on (default off)",
        cron="30 7 * * *",
        handler="okuro.ai_models.better:tick",
        timeout_seconds=600,
        kind=KIND_SCRIPT,
    ),
    # Models moved to the recycle bin ("No known use found" -> Move to recycle
    # bin) are deleted for real 30 days later (ai_models/recycle.py).
    DaemonTask(
        id="model-recycle-expire",
        description="Delete models that have been in okuro's recycle bin for 30 days",
        cron="20 7 * * *",
        handler="okuro.ai_models.recycle:expire_task",
        timeout_seconds=900,
        kind=KIND_SCRIPT,
    ),
    DaemonTask(
        id="refresh",
        description="Regenerate agent context files for all providers",
        cron="*/5 * * * *",
        handler="okuro.daemon._handlers:refresh_context",
        run_on_startup=True,
    ),
    DaemonTask(
        id="cortex",
        description="Auto-generate AGENT_HEADERs and rebuild codebase index",
        cron="*/5 * * * *",
        handler="okuro.daemon._handlers:refresh_cortex",
        # Was the 300 default. Measured 2026-10-05 with no enrich backlog:
        # 93-119 s warm, 209 s on the first run after a restart. The LLM enrich
        # step is capped separately (cortex.purpose.ENRICH_BUDGET_S), so a
        # backlog can no longer stretch a run; 600 leaves room for a cold run
        # plus that budget, at the cost of at most one skipped */5 tick.
        timeout_seconds=600,
        kind=KIND_MIXED,   # fast-draft only for weak-purpose sidecars
        tier=TIER_FAST,
        embeds=True,
    ),
    # "Deterministic" here has always meant "no orchestrator agent mandate" (see
    # the module docstring) — it never meant "no model call". The old wording
    # said "no LLM agent" and got read as the latter: a due job makes TWO calls,
    # deep-research (codex @ reasoning_effort=high — the priciest call any
    # daemon task makes) + translate. Only DUE jobs fire; an empty store is a
    # no-op tick.
    DaemonTask(
        id="media-recurring",
        description="Generate due recurring media briefs — direct delivery pipeline, no orchestrator agent, off the HTTP worker. Each due job makes 2 model calls: deep-research (web) + translate.",
        cron="*/5 * * * *",
        handler="okuro.peer.delivery.recurring_media:tick",
        timeout_seconds=1800,
        kind=KIND_LLM,
        tier=TIER_QUALITY,  # deep-research leg; the translate leg is standard
    ),
    DaemonTask(
        id="morning-brief",
        description="Mine last-24h activity, compose + render the spoken morning brief so audio is waiting before the user's morning arrival (06:00 UTC ~= 07:00-08:00 Europe/Zurich)",
        cron="0 6 * * *",
        handler="okuro.peer.delivery.morning_brief_daemon:generate_and_deliver",
        timeout_seconds=900,
        kind=KIND_MIXED,   # deterministic sanitiser fallback when the bridge fails
        tier=TIER_STANDARD,
    ),
    # --- A2 daemon-owned hygiene ---
    # Enforcement at the boundary: agents that skip session_report /
    # write_memory-with-care / etc. no longer let rot accumulate. These
    # handlers run regardless of agent discipline.
    DaemonTask(
        id="session-hygiene",
        description="Close orphaned sessions + aggregate provider compliance + "
                    "remove relay session rows idle > 30 days",
        cron="*/5 * * * *",
        handler="okuro.daemon._handlers:session_hygiene",
    ),
    DaemonTask(
        id="memory-hygiene",
        description="Decay + prune superseded/stale memories; kill doc-dump noise",
        cron="0 * * * *",
        handler="okuro.daemon._handlers:memory_hygiene",
    ),
    DaemonTask(
        id="thoughts-aging",
        description="Dismiss unseen opens > 30d; flag stuck opens > 14d",
        cron="0 2 * * *",
        handler="okuro.daemon._handlers:thoughts_aging",
    ),
    DaemonTask(
        id="wal-truncate",
        description="Checkpoint + truncate WAL so it doesn't grow unbounded",
        cron="*/10 * * * *",
        handler="okuro.daemon._handlers:wal_truncate",
    ),
    DaemonTask(
        id="db-vacuum",
        description="Measure okuro.db slack; full VACUUM at >= 1 GiB / 10% (restic dump fresh), else chunked incremental_vacuum",
        cron="0 3 * * 0",
        handler="okuro.daemon._handlers:db_vacuum",
        # Measured 2026-10-05 on a copy of the 10.2 GiB restic dump (WAL mode,
        # NVMe): VACUUM 67.9 s, quick_check 31.0 s. Plus up to 60 s waiting for
        # the write lock. 900 s is ~9x the measured run: a live database under
        # contention has room, a stuck one is still killed the same night
        # (killed = WAL frames discarded, DB unchanged, daemon-task-timeout).
        timeout_seconds=900,
    ),
    DaemonTask(
        id="secret-leak-alarm",
        description="Nightly read-only sweep of okuro, Claude Code, Codex and Antigravity session stores for any keyring value or the planted leak canary; push names-only on a hit",
        cron="40 3 * * *",
        handler="okuro.keyring.leak_alarm:alarm_task",
        # okuro DB dry-run measured 4 min on the 11.5 GB DB (scrub, 2026-10-14)
        # plus the CLI stores; 1800 s leaves ~4x headroom.
        timeout_seconds=1800,
        kind=KIND_SCRIPT,
    ),
    DaemonTask(
        id="cortex-prune",
        description="Tombstone cortex_docs rows whose file is gone (soft-delete) + vec-delete their vectors",
        cron="*/15 * * * *",
        handler="okuro.daemon._handlers:cortex_prune_stale",
    ),
    DaemonTask(
        id="cortex-reclaim",
        description="Weekly cortex self-heal: purge orphan vectors + reconcile newly-excluded docs (worktrees, data-JSON)",
        cron="30 3 * * 0",
        handler="okuro.daemon._handlers:cortex_reclaim",
        timeout_seconds=600,
    ),
    DaemonTask(
        id="memory-recall-gate",
        description="Daily recall regression check: run the memory eval against the live store and WARN if recall/MRR/junk-rejection fall below floor",
        cron="15 4 * * *",
        handler="okuro.daemon._handlers:memory_recall_gate",
        timeout_seconds=600,
    ),
    DaemonTask(
        id="trace-ingest",
        description="Ingest agent transcripts (claude-code etc.) into the raw-trace store",
        cron="*/10 * * * *",
        handler="okuro.trace:ingest_task",
        run_on_startup=True,
    ),
    DaemonTask(
        id="quote-check",
        description="Check each owner_quote against the owner's own messages in its "
                    "conversation; mark found / not_found (okuro.sense.quote_check)",
        cron="*/15 * * * *",
        handler="okuro.daemon._handlers:quote_check",
    ),
    # --- interaction analysis pipeline -------------------------------------
    # Ordered so each stage runs after its input exists: bridge and scan are
    # cheap and deterministic (hourly), analysis is the one model call
    # (weekly), tiering/compaction runs last and only touches sessions the
    # analysis has already read.
    DaemonTask(
        id="interaction-bridge",
        description="Link okuro telemetry session ids to provider-native trace ids (exact methods only)",
        cron="25 * * * *",
        handler="okuro.sense.interaction.bridge:bridge_sessions",
        kind=KIND_SCRIPT,
    ),
    DaemonTask(
        id="interaction-scan",
        description="Run friction/accuracy detectors over new sessions' input turns",
        cron="35 * * * *",
        handler="okuro.sense.interaction.detect:scan_sessions",
        kind=KIND_SCRIPT,
        timeout_seconds=900,
    ),
    DaemonTask(
        id="interaction-embed",
        description="Embed input-side turns for cross-session friction clustering",
        cron="45 */6 * * *",
        handler="okuro.sense.interaction.turns:embed_turns",
        kind=KIND_SCRIPT,
        timeout_seconds=1800,
    ),
    DaemonTask(
        id="interaction-analysis",
        description="Weekly: turn interaction markers into evidenced findings + gotcha memories",
        cron="30 3 * * 0",
        handler="okuro.sense.interaction.analyze:run_analysis",
        timeout_seconds=900,
        kind=KIND_LLM,
        tier=TIER_STANDARD,
    ),
    DaemonTask(
        id="interaction-improve",
        description="Route interaction markers to fixable okuro surfaces; propose changes into the signals queue and verify promoted ones",
        cron="0 5 * * 1",
        handler="okuro.sense.interaction.improve:run_improvements",
        timeout_seconds=1800,
        kind=KIND_LLM,
        tier=TIER_STANDARD,
    ),
    # Sunday 02:15, deliberately: compaction only frees pages onto the
    # freelist, and db-vacuum (Sun 03:00) is the only thing that returns them
    # to the OS. Running Monday 04:15 meant every week's reclaim sat unreturned
    # for six days and 23 hours before the NEXT Sunday's VACUUM saw it. 02:15
    # also keeps the compactor out of the 03:00-03:30 pileup (db-vacuum,
    # interaction-analysis, cortex-reclaim, session-retros).
    DaemonTask(
        id="interaction-lifecycle",
        description="Harvest raw-text extracts, re-tier traces by age, archive then compact analyzed sessions older than 30 days (input turns never compacted)",
        cron="15 2 * * 0",
        handler="okuro.sense.interaction.lifecycle:run_lifecycle",
        timeout_seconds=1800,
        kind=KIND_SCRIPT,
    ),
    DaemonTask(
        id="session-retros",
        description="Weekly causal post-mortem: diff low-score vs high-score sessions, persist gotcha memories",
        cron="0 3 * * 0",
        handler="okuro.sense.retros:run_retros_task",
        timeout_seconds=600,
        kind=KIND_LLM,
        tier=TIER_STANDARD,  # hardcodes provider="claude" — bypasses the router
    ),
    DaemonTask(
        id="memory-utility-decay",
        description="Weekly: decay confidence on memories whose surfacing correlates with lower compliance",
        cron="0 4 * * 0",
        handler="okuro.sense.memory_utility:auto_decay",
    ),
    DaemonTask(
        id="profile-enrich",
        description="Safety-net LLM rationale fill for profile rules (settings edits, raw DB changes)",
        cron="*/15 * * * *",
        handler="okuro.daemon._handlers:profile_enrich",
        kind=KIND_MIXED,   # no call when every rule already has a rationale
        tier=TIER_STANDARD,
    ),
    DaemonTask(
        id="telemetry-rotate",
        description="Rotate usage.jsonl past 10MB; prune archives older than 14 days",
        cron="0 3 * * *",
        handler="okuro.daemon._handlers:telemetry_rotate",
    ),
    DaemonTask(
        id="proactive-scan",
        description="Heuristic proactive suggester — emits signals from stale progress, stuck todos, aging thoughts, sysinfo pressure, session failures",
        cron="0 * * * *",
        handler="okuro.daemon._handlers:proactive_scan",
    ),
    DaemonTask(
        id="notes-extract",
        description="LLM note extractor — reads changed okuro notes, routes typed+tagged items to todos (incl. prose commitments), signals, and thoughts",
        cron="*/15 * * * *",
        handler="okuro.daemon._handlers:notes_extract",
        timeout_seconds=600,
        kind=KIND_MIXED,   # content-hash watermark — zero calls on an idle tick
        tier=TIER_STANDARD,
    ),
    DaemonTask(
        id="sources-poll",
        description="Sources — list every due creator / link / collection (yt-dlp, Playwright for logged-in collections), record first-sight items, apply the liveness contract (dead/recovered → one signal each)",
        cron="*/15 * * * *",
        handler="okuro.daemon._handlers:sources_poll",
        timeout_seconds=900,
        kind=KIND_SCRIPT,
    ),
    DaemonTask(
        id="sources-ingest",
        description="Sources — transcribe new items (okuro recogniser, GPU-leased), file transcripts in the cortex-searchable sources library, extract one action via the bridge (agy), route gated actions to todos",
        cron="*/10 * * * *",
        handler="okuro.daemon._handlers:sources_ingest",
        timeout_seconds=1500,
        kind=KIND_MIXED,   # no backlog → no model call
        tier=TIER_FAST,
    ),
    DaemonTask(
        id="sources-briefing",
        description="Sources — the daily email briefing: hourly check, sends once per local day at briefing send_at, styled in the configured design system, tagged 'Made with okuro'; watermark stamps items only after a real send",
        cron="5 * * * *",
        handler="okuro.daemon._handlers:sources_briefing",
        timeout_seconds=600,
        kind=KIND_SCRIPT,
    ),
    DaemonTask(
        id="library-watch",
        description="Library discover — run every library watch whose cron is due: search open-licence sources for the project's intents, brief new matches (one inbox signal + report) or, in auto mode, ingest the top ones within the watch's item/MB caps. No watch due → no-op.",
        cron="0 * * * *",
        handler="okuro.daemon._handlers:library_watch",
        run_on_startup=False,
        timeout_seconds=1800,
        kind=KIND_MIXED,   # 1 LLM call only when a project's intents are stale
        tier=TIER_STANDARD,
        embeds=True,       # relevance + near-duplicate scoring
    ),
    DaemonTask(
        id="proactive-advisor",
        description="LLM continuation advisor — daily 06:30 cross-source scan of active projects for near-complete work; emits continuation signals via claude",
        cron="30 6 * * *",
        handler="okuro.daemon._handlers:proactive_advise",
        timeout_seconds=900,
        kind=KIND_LLM,
        tier=TIER_STANDARD,  # hardcodes provider="claude" — bypasses the router
    ),
    DaemonTask(
        id="inbox-reduce",
        description="Project producer rows into the inbox overlay with salience",
        cron="*/30 * * * *",
        handler="okuro.daemon._handlers:inbox_reduce",
        run_on_startup=True,
    ),
    # Surfacing gate — promotes high-value 'new' rows to 'surfaced'. MUST be
    # listed AFTER inbox-reduce so on startup reduce populates 'new' first,
    # then the heartbeat applies the gate. Silent-when-empty, defer-when-busy.
    DaemonTask(
        id="inbox-heartbeat",
        description="Apply the inbox surfacing gate — promote high-value 'new' rows to 'surfaced' (silent-when-empty, defer-when-busy)",
        cron="*/30 * * * *",
        handler="okuro.daemon._handlers:inbox_heartbeat",
        run_on_startup=True,
    ),
    # The human queue (runs parked on the owner, his open questions, agents
    # waiting on his word) on its own short clock — see the handler for why 30
    # minutes is too slow for the landing screen. Queue tables only.
    DaemonTask(
        id="human-queue-refresh",
        description="Re-project only the human queue (gates, owner questions, waiting asks) into the inbox and shelve it, so NOW shows a parked or answered run within 5 minutes",
        # Offset by 2 min: */5 would land on :00 and :30 with the full
        # inbox-reduce, and two reduce passes would write at once.
        cron="2-59/5 * * * *",
        handler="okuro.daemon._handlers:human_queue_refresh",
        timeout_seconds=120,
    ),
    DaemonTask(
        id="commitment-infer",
        description="LLM-infer per-session implicit follow-ups from recent provider sessions; store as commitments (TTL 7d) surfaced via the inbox",
        cron="*/15 * * * *",
        handler="okuro.daemon._handlers:commitment_infer",
        timeout_seconds=900,
        run_on_startup=False,
        kind=KIND_MIXED,   # bounded by _MAX_SESSIONS; no call without new sessions
        tier=TIER_STANDARD,  # hardcodes provider="claude" — bypasses the router
    ),
    # Daily 05:45, and the slot is picked against WORST-CASE end times rather
    # than start times — a task's cron says when it begins, its timeout says
    # how long it can still be holding the writer lock. Live registry:
    #
    #   02:15 Sun  interaction-lifecycle  the COMPACTOR, which nulls the very
    #                                     bodies this task reads
    #   03:00 Sun  db-vacuum              exclusive lock on the whole database
    #   03:30 Sun  cortex-reclaim, interaction-analysis
    #   04:00 *    full-suite             timeout 3600s -> can run until 05:00
    #   04:15 *    memory-recall-gate     -> until 04:25
    #   05:00 *    browser-gates          timeout 2400s -> until 05:40
    #   05:00 Mon  interaction-improve    timeout 1800s -> until 05:30
    #   06:00 *    morning-brief
    #
    # 04:45 was wrong: full-suite's worst case reaches 05:00, so on a slow
    # night the two overlapped. 05:30 clears full-suite but lands exactly on
    # interaction-improve's Monday worst-case tail. 05:45 is clear of both at
    # the start boundary, which is the one that can be reasoned about.
    #
    # This task's own worst case is nominally 3600s, but that is a ceiling, not
    # an expectation: distill.daily_token_budget (200k) caps tier-1 at roughly
    # 60 sessions per night at ~13.5k characters each, so a real run is minutes.
    # Its tail can reach morning-brief only in a pathological case, and that
    # overlap is the cheap one — morning-brief reads, this writes distill_*
    # tables nothing else touches.
    #
    # Conservative by construction: it skips any session the ingester touched
    # in the last 24h (resume-safety), caps at MAX_SESSIONS_PER_RUN, and stops
    # tier-1 at distill.daily_token_budget. Tier-0 is free; tier-1 is one cheap
    # call per session — hence `mixed`, not `llm`: a night with no finished new
    # sessions makes zero model calls.
    DaemonTask(
        id="distill-pipeline",
        description="Map new trace sessions into the distill corpus — tier-0 triage + tier-1 facets, inside distill.daily_token_budget. No judging, no deletion.",
        cron="45 5 * * *",
        handler="okuro.sense.distill.pipeline:run_distill_pipeline",
        timeout_seconds=3600,
        kind=KIND_MIXED,
        tier=TIER_FAST,
        embeds=True,   # one embedding per extracted facet
    ),
    # Sunday 07:15, weekly, and the slot is picked against WORST-CASE END times
    # the same way distill-pipeline's was. What has to be clear of it:
    #
    #   05:45 *    distill-pipeline    timeout 3600s -> can run until 06:45.
    #                                  This task READS the clusters that one
    #                                  writes, so it must not merely avoid it —
    #                                  it must follow it.
    #   06:00 *    morning-brief
    #   06:30 *    proactive-advisor   timeout 900s  -> until 06:45
    #
    # 07:15 clears both 06:45 boundaries with half an hour in hand. Sunday
    # rather than Monday keeps it off interaction-improve's day (Mon 05:00 ->
    # 05:30), which is the other writer into interaction_improvements; they do
    # not conflict on rows, but sharing a morning would make a slow week's
    # attribution ambiguous for no gain.
    #
    # WEEKLY, not daily, and not folded into distill-pipeline. Mining is the
    # only quality-tier spend in the pipeline and its input is a k-means map
    # that barely moves between two nightly passes — running it daily would pay
    # 7x for the same clusters. Folding it into the daily task would also tie
    # the expensive tier's schedule to the cheap one's, which is the coupling
    # that makes a budget hard to reason about.
    #
    # Declared `mixed`: lesson maintenance is deterministic SQL and always
    # runs, while mining calls a model only when BOTH switches are open —
    # distill.mining_enabled (ships false) and tier-1 coverage over
    # distill.mining_min_tier1_coverage (4% today against a 60% gate). So this
    # task is dormant-but-reporting on both counts right now, and an idle run
    # costs nothing.
    DaemonTask(
        id="distill-lessons",
        description="Mine corroborated defects per cluster into lessons, run the ACE lifecycle, and emit active lessons onto the existing interaction_improvements lifecycle. Dormant until tier-1 coverage and distill.mining_enabled both allow it.",
        cron="15 7 * * 0",
        handler="okuro.sense.distill.pipeline:run_lesson_pipeline",
        timeout_seconds=1800,
        kind=KIND_MIXED,
        tier=TIER_QUALITY,   # one call per cluster WITH a corroborated finding
        embeds=True,         # one embedding per lesson, for dedup
    ),
    # The weekly decision batch (owner decision 2026-11-23, L1): five lesson
    # candidates, one per distinct defect, into "Needs you". Monday morning,
    # after Sunday's mining; on startup too, so a deploy mid-week still gives
    # him this week's five. Idempotent per ISO week — it never refills.
    DaemonTask(
        id="lesson-review-batch",
        description="Pick this week's five lesson candidates (one per distinct defect) for the owner's Needs you queue",
        cron="0 7 * * 1",
        handler="okuro.sense.distill.review_batch:pick_week",
        run_on_startup=True,
        timeout_seconds=120,
        kind=KIND_SCRIPT,
    ),
    # Subscription budget of the cloud CLIs (claude, codex, antigravity):
    # samples for the WORK › BRIDGE budget panel and reminders when a window
    # nears its limit. Two small HTTPS reads + one file scan; no inference.
    DaemonTask(
        id="provider-quota",
        description="Poll the claude / codex / antigravity subscription windows (used %, reset time), keep the history, remind before a window runs out",
        cron="*/5 * * * *",
        handler="okuro.bridge.quota:main",
        run_on_startup=True,
        timeout_seconds=180,
    ),
    # Retire cleanly merged worktrees of okuro's own repo (owner rule
    # 2026-10-04). The post-merge hook prunes right after a merge; this sweep
    # catches trees that became clean or idle later. Every check is in
    # okuro.repos.worktree_prune — a dirty, locked, busy or unmerged tree stays.
    DaemonTask(
        id="worktree-prune",
        description="Remove worktrees merged into main that are clean, unlocked and not in use (git worktree remove + branch -d); report what stayed and why",
        cron="30 4 * * *",
        handler="okuro.repos.worktree_prune:daemon_sweep",
        timeout_seconds=600,
    ),
    # New person names in okuro memory (owner decisions 87d531b2, f40bc130,
    # 5064ac04; okuro.peer.name_scan). Nightly, in a small batch, at background
    # priority on the LOCAL model only (bridge capability local-only: refused,
    # never rerouted); a busy-GPU night is skipped and the watermark resumes.
    # Reads only the projects the owner ticked and keeps names + counts + memory
    # ids, never text. MIXED: most memories need no model call (no project
    # ticked, no capitalised word left), the rest one call each.
    DaemonTask(
        id="people-name-scan",
        description="New names in okuro memory: read the memories written since the last run in the projects the owner ticked, on the LOCAL model only (refused = skipped, resumes next night); keep only the name, counts and memory ids, forgotten after 30 days. Silent until the owner ticks the project list, and when nothing is new",
        cron="50 3 * * *",
        handler="okuro.peer.name_scan:scan_task",
        timeout_seconds=3600,
        kind=KIND_MIXED,
        tier=TIER_STANDARD,
    ),
    DaemonTask(
        id="people-name-digest",
        description="Weekly todo 'N new people okuro saw — add any?' (names nobody; N counts only names new since the last digest; none when N is 0) and forget name candidates past 30 days, on nights without a scan too. No model call",
        cron="0 8 * * 1",
        handler="okuro.peer.name_scan:digest_task",
        timeout_seconds=300,
    ),
    # Working screenshots (okuro.sense.working_images): image files agents
    # captured while working — session scratchpads, .playwright-mcp output,
    # $OKURO_HOME/scratch — removed once older than working_images.max_age_days.
    # An image an agent put in an artifact was COPIED into the permanent
    # artifact store at write time, so no working copy is ever needed after.
    DaemonTask(
        id="working-image-sweep",
        description="Remove agents' working screenshots older than working_images.max_age_days (artifact images live in their own store and are never touched)",
        cron="45 4 * * *",
        handler="okuro.sense.working_images:daemon_sweep",
        timeout_seconds=900,
    ),
    # health_alerts answered "what is wrong" only to an open web UI: on
    # 2026-10-05 a 10.5 h cortex run and a nightly backup failing went untold.
    # This pushes each CAUSE once (new · resolved · daily reminder) through
    # okuro.notify. Its own death is covered from outside: the
    # okuro-health-watch timer reads the heartbeat this writes.
    DaemonTask(
        id="health-push",
        description="Push okuro's health causes to the owner's phone: once when one appears, once when it clears, a reminder a day while it stays. Silent when healthy.",
        cron="*/5 * * * *",
        handler="okuro.system.health_push:evaluate",
        timeout_seconds=120,
    ),
    DaemonTask(
        id="inbox-hygiene",
        description="Purge terminal-state inbox rows (superseded/expired) + expired commitments so the tables stay bounded",
        cron="0 4 * * *",
        handler="okuro.daemon._handlers:inbox_hygiene",
        run_on_startup=False,
    ),
]


def load_user_overrides() -> dict[str, dict]:
    """Read ``~/.okuro/daemon/config.yaml`` and return per-task overrides.

    Expected format::

        tasks:
          reminders:
            cron: "*/2 * * * *"
          obsidian-sync:
            enabled: false

    Returns a mapping ``{task_id: {field: value, ...}}``.
    """
    if not CONFIG_PATH.is_file():
        return {}
    try:
        data = yaml.safe_load(CONFIG_PATH.read_text())
        if not isinstance(data, dict):
            return {}
        return data.get("tasks", {}) or {}
    except Exception as exc:
        log.warning("Failed to read daemon config %s: %s", CONFIG_PATH, exc)
        return {}


_OVERRIDE_FIELDS = {"cron", "enabled", "run_on_startup", "timeout_seconds"}


# Task ids dropped by the LAST call to get_all_tasks() because the feature
# that declares them is switched off. Same job as
# ``mcp._registry.WITHHELD_TOOL_NAMES``: without it, a job that vanishes from
# the scheduler is indistinguishable from a job that was never written, and
# the first question anyone asks is "where did it go".
#
# REBUILT, not appended. The MCP registry loads once per process, so appending
# there is safe; get_all_tasks() runs on every daemon reload and on every hit
# of /api/schedules, and an append-only list would grow without bound.
WITHHELD_TASK_IDS: list[str] = []


def get_all_tasks(
    overrides: Optional[dict[str, dict]] = None,
    include_withheld: bool = False,
) -> list[DaemonTask]:
    """Return the merged task list (builtins + user overrides).

    Callers can pass *overrides* directly (useful for testing) or leave it
    ``None`` to read from the config file.

    Tasks belonging to a switched-off feature are DROPPED. This is the single
    enumerator every scheduling path goes through — ``Scheduler.__init__``,
    ``Scheduler.reload`` and the kind-drift alarm — so gating here is what
    makes the release maturity switch reach cron at all. A tool, a command and
    a route all wait to be asked; a timer does not, so a feature whose jobs are
    the feature is not off until they are.

    *include_withheld* is for the surfaces that must show a withheld job AS
    withheld rather than as missing (``GET /api/schedules``). Those callers
    read :data:`WITHHELD_TASK_IDS`, or
    :func:`okuro.features.feature_owning`, to label what they got back.

    Withheld is not the same as ``enabled=False``: that flag is the user's,
    saved in their own config, and nothing here writes it. A withheld task
    keeps whatever override the user saved and picks it up again when the
    feature is turned on.
    """
    if overrides is None:
        overrides = load_user_overrides()

    # Import inside the call, not at module scope: okuro.features reads
    # ~/.okuro/config.yaml fresh per call by design, and this module is
    # imported by the CLI at startup where a config read is not wanted yet.
    try:
        from okuro.features import withheld_daemon_tasks

        withheld = withheld_daemon_tasks()
    except Exception as exc:  # noqa: BLE001 — a broken switch must not stop the daemon
        log.warning("features: could not read the daemon-task switch (%s)", exc)
        withheld = frozenset()

    WITHHELD_TASK_IDS[:] = [t.id for t in BUILTIN_TASKS if t.id in withheld]

    tasks: list[DaemonTask] = []
    for task in BUILTIN_TASKS:
        if task.id in withheld and not include_withheld:
            continue
        merged = copy.copy(task)
        if task.id in overrides:
            patch = overrides[task.id]
            for key, val in patch.items():
                if key in _OVERRIDE_FIELDS:
                    setattr(merged, key, val)
                else:
                    log.warning("Ignoring unknown override field %r for task %r", key, task.id)
        tasks.append(merged)

    return tasks


def _write_config(data: dict) -> None:
    """Atomically write the daemon config.yaml (temp file + os.replace)."""
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_PATH.with_name(CONFIG_PATH.name + ".tmp")
    tmp.write_text(yaml.safe_dump(data, sort_keys=True, default_flow_style=False))
    os.replace(tmp, CONFIG_PATH)


def _read_config() -> dict:
    """Return the parsed config.yaml as a dict (empty on absent/malformed)."""
    if not CONFIG_PATH.is_file():
        return {}
    try:
        data = yaml.safe_load(CONFIG_PATH.read_text())
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        log.warning("Failed to read daemon config %s: %s", CONFIG_PATH, exc)
        return {}


def save_task_override(task_id: str, patch: dict) -> dict:
    """Merge *patch* into the persisted override for *task_id*; write config.yaml.

    Only fields in :data:`_OVERRIDE_FIELDS` are persisted; unknown keys are
    dropped with a warning. Returns the resulting per-task override dict.
    Raises ``KeyError`` if *task_id* is not a builtin task.
    """
    if not any(t.id == task_id for t in BUILTIN_TASKS):
        raise KeyError(f"Unknown daemon task {task_id!r}")

    data = _read_config()
    tasks = data.get("tasks")
    if not isinstance(tasks, dict):
        tasks = {}
    entry = dict(tasks.get(task_id) or {})
    for key, val in patch.items():
        if key in _OVERRIDE_FIELDS:
            entry[key] = val
        else:
            log.warning("Ignoring unknown override field %r for task %r", key, task_id)
    tasks[task_id] = entry
    data["tasks"] = tasks
    _write_config(data)
    return entry


def clear_task_override(task_id: str) -> None:
    """Remove any persisted override for *task_id* (reset to builtin default)."""
    data = _read_config()
    tasks = data.get("tasks")
    if isinstance(tasks, dict) and task_id in tasks:
        del tasks[task_id]
        data["tasks"] = tasks
        _write_config(data)
