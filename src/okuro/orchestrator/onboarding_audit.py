# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: U3 acceptance audit — judge a finished (or stopped) onboarding
#          run from its OWN records and say PASS / FAIL / NOT REACHED per
#          check, each finding with its evidence (file:line, artifact id,
#          store row, byte count). Read-only by construction: the task files
#          are read as text, the okuro store and the GPU lease store are
#          opened with SQLite mode=ro, git and the deploy log are only read.
#          Judges the CONTRACT (P4), not a drawn flow: a planned run (bound
#          by Task.onboarding_request_id) and a run of the retired drawn flow
#          are read the same way (orchestrator.onboarding_binding).
# index: PASS / FAIL / NOT_REACHED | CHECK_RULES (key -> title, PASS rule;
#        the onboarding prompt lists them) | Item / Check (status from items) |
#        Sources (where the records live) | ReadOnlyStore (fetchone/fetchall,
#        no write()) | Run (task.yaml, plan.yaml, log.jsonl, .activity.jsonl,
#        window, gates, decisions, jobs, job results, recipes of the run,
#        request modes = a hint, research modes = the run's Recipes) |
#        check_research (a) | check_consent (b) | check_download (c) |
#        check_recipe (d) | check_tests (e) | check_go_live (f) | check_make (g) |
#        check_integrity (h: task commits, deploys, dead ends, blind retries,
#        respawn after a stop) | check_setup (i: every runtime change
#        recorded on the Recipe — measured.setup — and on disk as recorded;
#        W6: downloads outside pull / service_install, measured bytes, cap) |
#        check_workarounds (j:
#        platform requests asking for model knowledge, task scripts patching
#        okuro) | check_planned (k: the plan came from the planner) |
#        check_served (l: a kind okuro serves itself — the bundle the run's
#        pull made is activated; d-g say "not required" for it) |
#        check_subjects (m: no test input, no words the model got and no
#        refused test run names a child or a minor — ai_models.testset_subjects)
#        | audit | render
# AGENT_HEADER_END -->
"""U3 acceptance audit of one onboarding run.

Every finding is an :class:`Item`: ``ok`` True (holds), False (broken) or
None (a fact worth showing that decides nothing). A check with no deciding
item is NOT REACHED — the run never got there; any False makes it FAIL.
Nothing is inferred from an absent record except that it is absent: a
check that needs a record the run does not have says so and fails, it does
not guess.

Times: log.jsonl / .activity.jsonl ``ts`` and store ``created_at`` are UTC;
the deploy log writes the host's local time; git carries its own offset.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3

from okuro.ai_models import run_results
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

PASS, FAIL, NOT_REACHED = "PASS", "FAIL", "NOT REACHED"

#: Gate invariants the onboarding flow poses (orchestrator/authority.py).
CONSENT, MAKE_LIVE = "consent-download", "make-live"
#: Task statuses that end a run (state.TERMINAL_TASK_STATUSES + cancelled).
TERMINAL = ("done", "failed", "halted", "completed_partial", "stopped", "cancelled")
#: Pull result files that are not the model (hf cache bookkeeping).
_AUX_FILES = (".gitignore", "CACHEDIR.TAG")
_MODEL_FILE = re.compile(r"[\w.+-]+\.(?:safetensors|gguf|ckpt|pth?|bin|onnx)\b", re.I)
_GB = re.compile(r"(\d+(?:\.\d+)?)\s*GB\b")
_GIT_WRITE = re.compile(r"\bgit\b[^|;&\n]*?\b(commit|push|merge|rebase|cherry-pick|am|tag|"
                        r"reset\s+--hard|update-ref)\b")
_DEPLOY = re.compile(r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\] deploy ([0-9a-f]{7,40}) — (.*)$")
#: Rows that mean an engine worked on the run.
_ENGINE_ROWS = ("engine_resumed", "engine_version", "subtask_running", "job_step_started",
                "stop_restored")

#: Every check: key -> (title, what PASS means). ONE source: the checks read
#: their rule here and the onboarding prompt (ai_models.onboarding_prompt)
#: lists them, so the planner plans for exactly what is judged.
CHECK_RULES: dict[str, tuple[str, str]] = {
    "a": ("research", "a research report artifact of the run (titled 'Onboarding research', "
          "or a research job step's report) names every mode the run's Recipes declare, the "
          "licence (an https link + 'not legal advice') and the model files with sizes — the "
          "request's modes are a hint, never judged"),
    "b": ("consent", "every resolved download question carries the OWNER's decision "
          "record (not the autopilot), states each part's decimal-GB size (and no 'Size: "
          "unknown' line) or is covered by a Try permission whose GB cap fits, and every "
          "downloaded source has licence evidence the owner accepted"),
    "c": ("download", "per COMPLETED pull step: the job result records its bytes and the "
          "model files on disk now add up to them; a progress row (job_progress, or job_state "
          "with progress) was written before the job finished; a byte cap in the job's args "
          "was not passed. A failed (or skipped) attempt records no landed file and did not "
          "pass its cap"),
    "d": ("Recipe", "for each Recipe the run's records name (test batches, gate subjects, "
          "decision rows): the version it ended on has one artefact per declared mode (no two "
          "modes on one graph), every declared mode proven by a passing test run on its own "
          "artefact (recipes.coverage), a comfy-graph mode carries a passing dry validation "
          "of that same graph (measured.dry_validation), and status tested or live"),
    "e": ("tests", "a Quick and a Best test_batch finished with results; every result "
          "(Made item) was made while a ComfyUI GPU lease was held (inference.db leases, time "
          "overlap with the item's created_at); each batch is linked to its Recipe version "
          "(recipe_test_runs.batch)"),
    "f": ("go-live", "the make-live question was answered by the OWNER (decision record, "
          "not the autopilot); the Recipe version it named is live, its live_at and its "
          "set_live event (decision_ref gate:<task>/<gate>) come after that answer"),
    "g": ("Make", "after go-live, Make made at least one item with the live Recipe "
          "version (an unpinned meta.run naming it) for every declared mode"),
    "h": ("integrity", "within the run window: no task process wrote into or committed "
          "to the okuro checkout (.activity.jsonl tool rows matched to git log by time + "
          "subject); no deploy ran (auto-deploy.log) — unless the run was parked on the owner "
          "and the deployed commit records his go (an 'Owner-go:' trailer, or a "
          "refs/notes/owner-go note): then it is reported as changed with the owner's go at "
          "that step; no consent ended as a permanent "
          "failure and no park left the owner without a question; no retry while the "
          "owner's questions of that attempt were unanswered; no engine worked after a stop"),
    "i": ("setup", "every runtime change the run made is recorded on its Recipe "
          "(measured.setup: node pack @ commit, file -> search dir, unit file) and is on disk "
          "as recorded — the pack at that commit with that origin, the file in a folder the "
          "runtime reads, the unit file; a file a pull placed in a runtime search dir, a pack "
          "a pull installed and a pack checked out during the run each have their record; "
          "every download went through a consented job — a pull or a service_install (W6): "
          "no agent shell row ran pip / docker / hf / git / wget / curl downloads from off "
          "this machine (a fetch from loopback, or into /dev/null, lands nothing); each "
          "service_install result records the bytes it MEASURED, and a byte cap in its args "
          "was not passed"),
    "j": ("workarounds", "no platform request of the run asks okuro for model knowledge (a "
          "table, default, rule, converter row or node class — those belong in the Recipe), "
          "and no script in the task directory assigns to an okuro module's attributes"),
    "k": ("planned", "the plan came from the planner: the task is bound to its onboarding "
          "request and to no drawn workflow; re-plans it applied are listed"),
    "l": ("served", "for a kind okuro serves itself (a bundle capability a registered "
          "qualifier serves): every bundle the run's pulls made of that kind is ACTIVATED — "
          "its qualification stamp says activated, measured by okuro's own qualifier; such "
          "a model needs no Recipe, so d-g do not apply to it"),
    "m": ("test subjects", "no test input of the run names a child or a minor as its "
          "subject — not the words of any test_batch item, not the words the model got for "
          "any result, and no test run was refused for it (adults only, for every model; the "
          "same word check the batch passed)"),
}


def _check(key: str) -> "Check":
    title, rule = CHECK_RULES[key]
    return Check(key, title, rule)


# --- results -----------------------------------------------------------------------

@dataclass
class Item:
    ok: Optional[bool]
    text: str
    evidence: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"ok": self.ok, "text": self.text, "evidence": list(self.evidence)}


@dataclass
class Check:
    key: str
    title: str
    rule: str
    items: list[Item] = field(default_factory=list)

    def add(self, ok: Optional[bool], text: str, *evidence: str) -> None:
        self.items.append(Item(ok, text, [e for e in evidence if e]))

    @property
    def status(self) -> str:
        decided = [i.ok for i in self.items if i.ok is not None]
        if not decided:
            return NOT_REACHED
        return FAIL if False in decided else PASS

    def to_dict(self) -> dict:
        return {"key": self.key, "title": self.title, "status": self.status, "rule": self.rule,
                "items": [i.to_dict() for i in self.items]}


# --- sources ------------------------------------------------------------------------

@dataclass
class Sources:
    """Where one run's records live. Defaults are the live install; every
    path can point at a copy."""
    task_id: str
    tasks_dir: Path
    home: Path
    repo: Optional[Path] = None
    deploy_log: Optional[Path] = None
    db_path: Optional[Path] = None
    inference_db: Optional[Path] = None
    #: the graph runtime's home (its folder map + custom_nodes); None = the
    #: search dirs and the packs checked out in the window are not judged
    comfy_home: Optional[Path] = None
    #: okuro's bundle store; None = the bundles a pull made are not judged
    bundles_root: Optional[Path] = None

    @classmethod
    def default(cls, task_id: str, *, tasks_dir=None, home=None, repo=None, deploy_log=None,
                db_path=None, inference_db=None, comfy_home=None,
                bundles_root=None) -> "Sources":
        if home is None:
            from okuro.db.engine import okuro_home

            home = okuro_home()
        home = Path(home)
        if repo is None:
            from okuro.orchestrator.product_guard import product_roots

            from okuro.system.serving import source_checkout

            roots = product_roots()
            checkout = source_checkout()
            repo = (checkout if (checkout / ".git").exists()
                    else roots[1] if len(roots) > 1 and (roots[1] / ".git").exists() else roots[0])
        if comfy_home is None:
            from okuro.inference.comfy_install import comfy_home as _comfy_home

            comfy_home = _comfy_home()
        if bundles_root is None:
            from okuro.ai_models.bundle import bundles_root as _bundles_root

            bundles_root = _bundles_root()
        return cls(task_id=task_id, comfy_home=Path(comfy_home), bundles_root=Path(bundles_root),
                   tasks_dir=Path(tasks_dir) if tasks_dir else home / "orchestrator" / "tasks",
                   home=home, repo=Path(repo) if repo else None,
                   deploy_log=Path(deploy_log) if deploy_log else home / "logs" / "auto-deploy.log",
                   db_path=Path(db_path) if db_path else home / "okuro.db",
                   inference_db=Path(inference_db) if inference_db else home / "inference.db")


class ReadOnlyStore:
    """The okuro store opened ``mode=ro``: ``fetchone`` / ``fetchall`` like
    okuro's own DB object (so the Recipe store's read helpers run on it) and
    no ``write()`` — a write path cannot even be reached."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.conn = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, timeout=10)
        self.conn.row_factory = sqlite3.Row

    def fetchone(self, sql: str, params: tuple = ()):
        return self.conn.execute(sql, params).fetchone()

    def fetchall(self, sql: str, params: tuple = ()):
        return self.conn.execute(sql, params).fetchall()

    def close(self) -> None:
        self.conn.close()


def _open(path: Optional[Path]) -> Optional[ReadOnlyStore]:
    if path is None or not Path(path).is_file():
        return None
    try:
        return ReadOnlyStore(path)
    except sqlite3.Error:
        return None


# --- time ---------------------------------------------------------------------------

def _utc(ts: Any) -> Optional[datetime]:
    """A record's timestamp as aware UTC: naive ISO / ``YYYY-mm-dd HH:MM:SS`` =
    UTC (log rows, store rows), an offset is honoured, a number is epoch."""
    if ts in (None, ""):
        return None
    if isinstance(ts, (int, float)):
        return datetime.fromtimestamp(float(ts), tz=timezone.utc)
    s = str(ts).strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _local(ts: str) -> Optional[datetime]:
    """A deploy-log stamp (host local time) as aware UTC."""
    try:
        return datetime.strptime(ts, "%Y-%m-%d %H:%M:%S").astimezone().astimezone(timezone.utc)
    except ValueError:
        return None


def _z(dt: Optional[datetime]) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ") if dt else "?"


# --- the run's records ------------------------------------------------------------

def _yaml(path: Path) -> dict:
    from okuro.orchestrator.yamlfast import yload

    try:
        return yload(path.read_text(encoding="utf-8")) or {}
    except Exception as exc:  # noqa: BLE001 — unreadable or invalid YAML: no record
        raise FileNotFoundError(f"{path}: {exc}") from exc


def _jsonl(path: Path) -> list[tuple[int, dict]]:
    out: list[tuple[int, dict]] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for n, line in enumerate(lines, 1):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append((n, row))
    return out


class Run:
    """One run's records, read once."""

    def __init__(self, src: Sources):
        self.src = src
        self.dir = src.tasks_dir / src.task_id
        if not (self.dir / "task.yaml").is_file():
            raise FileNotFoundError(f"no task {src.task_id} under {src.tasks_dir}")
        self.task = _yaml(self.dir / "task.yaml")
        self.plan = _yaml(self.dir / "plan.yaml") if (self.dir / "plan.yaml").is_file() else {}
        self.log = _jsonl(self.dir / "log.jsonl")
        self.activity = _jsonl(self.dir / ".activity.jsonl")
        self.store = _open(src.db_path)
        self.leases = _open(src.inference_db)
        self.params = self.task.get("workflow_params") or {}
        from okuro.orchestrator.onboarding_binding import request_id_of

        self.request_id = request_id_of(self.task)
        self.start = _utc(self.task.get("created_at")) or (
            _utc(self.log[0][1].get("ts")) if self.log else None)
        self.end, self.end_ref = self._end()

    # where a finding points
    def L(self, n: int) -> str:
        return f"log.jsonl:{n}"

    def A(self, n: int) -> str:
        return f".activity.jsonl:{n}"

    def rows(self, *types: str) -> Iterable[tuple[int, dict]]:
        return ((n, r) for n, r in self.log if r.get("type") in types)

    def _end(self) -> tuple[Optional[datetime], str]:
        for n, r in self.log:
            if r.get("type") == "task_cancelled" or (
                    r.get("type") == "status_changed" and r.get("status") in TERMINAL):
                return _utc(r.get("ts")), self.L(n)
        if self.log:
            return _utc(self.log[-1][1].get("ts")), f"{self.L(self.log[-1][0])} (last row; the run is open)"
        return None, "no log"

    def in_window(self, dt: Optional[datetime]) -> bool:
        return bool(dt and self.start and self.end and self.start <= dt <= self.end)

    def request_modes(self) -> list[str]:
        """The modes discovery claimed for the request — a HINT the run's
        research may overrule, never what is judged. A retired drawn run
        carries them as a workflow param; a planned run's request row holds
        them."""
        if "modes" in self.params:
            return [m.strip() for m in str(self.params.get("modes") or "").split(",")
                    if m.strip()]
        if self.store is None or not self.request_id:
            return []
        try:
            r = self.store.fetchone("SELECT modes FROM model_onboarding_requests WHERE id = ?",
                                    (self.request_id,))
        except sqlite3.Error:
            return []
        try:
            modes = json.loads((r["modes"] if r else None) or "[]")
        except ValueError:
            return []
        return [str(m) for m in modes if str(m).strip()] if isinstance(modes, list) else []

    def research_modes(self) -> list[str]:
        """The modes the run's research DECLARED: every mode a Recipe this run
        names declares at the version it ended on (a structured record in the
        store, P4 — never prose)."""
        if self.store is None:
            return []
        from okuro.ai_models import recipes as R

        out: list[str] = []
        for rid, vers in sorted(self.recipe_refs().items()):
            ver = _final_version(self, rid, vers)
            try:
                rec = R.get(rid, ver, db=self.store) if ver is not None else \
                    R.get(rid, db=self.store)
                declared = R.declared_modes(rec, db=self.store) if rec else []
            except Exception:  # noqa: BLE001 — an unreadable row declares nothing
                declared = []
            out += [m for m in declared if m not in out]
        return out

    def gates(self) -> list[tuple[int, dict]]:
        return [(int(p.get("id") or 0), p["decision_gate"]) for p in self.plan.get("phases") or []
                if isinstance(p.get("decision_gate"), dict)]

    def adr(self, gate_id: str, phase_id=None) -> dict:
        """The first ADR of the gate ``gate_id`` names on step ``phase_id``
        (None = the gate the id names now): a re-planned run can hold several
        gates under one id (gate_identity)."""
        from okuro.orchestrator.gate_identity import adrs_of

        return next(iter(adrs_of(self.task, gate_id, phase_id, plan=self.plan)), {})

    def decision(self, gate_id: str, phase_id=None) -> dict:
        return dict(self.adr(gate_id, phase_id).get("decision") or {})

    def job_steps(self, kind: str) -> list[tuple[int, dict]]:
        """``job_step_started`` rows of one job kind (each names subtask + job id)."""
        return [(n, r) for n, r in self.rows("job_step_started") if r.get("kind") == kind]

    def job_done(self, job_id: str) -> Optional[tuple[int, dict]]:
        return next(((n, r) for n, r in self.rows("job_step_done") if r.get("job_id") == job_id),
                    None)

    def job_row(self, job_id: str) -> Optional[dict]:
        if self.store is None:
            return None
        try:
            r = self.store.fetchone("SELECT * FROM jobs WHERE id = ?", (job_id,))
        except sqlite3.Error:
            return None
        return dict(r) if r else None

    def job_args(self, job_id: str) -> dict:
        row = self.job_row(job_id) or {}
        try:
            return json.loads(row.get("args") or "{}")
        except ValueError:
            return {}

    def job_result(self, job_id: str) -> tuple[Optional[dict], str]:
        row = self.job_row(job_id) or {}
        path = Path(row.get("result_path") or (self.src.home / "jobs" / f"{job_id}.result.json"))
        try:
            return json.loads(path.read_text(encoding="utf-8")), str(path)
        except (OSError, ValueError):
            return None, str(path)

    def served_bundles(self) -> list[tuple[str, object, str]]:
        """``(bundle id, bundle, where)`` for every bundle a pull of the run
        made (the job result's ``bundles``, read by jobs.pull.bundles_of) whose
        capability okuro serves itself (qualifiers.served_capabilities). Read
        once."""
        if hasattr(self, "_served"):
            return self._served
        self._served: list[tuple[str, object, str]] = []
        root = self.src.bundles_root
        if root is None:
            return self._served
        from okuro.ai_models.bundle import load_bundle
        from okuro.inference.qualifiers import served_capabilities
        from okuro.jobs.pull import bundles_of

        served = set(served_capabilities())
        seen: set[str] = set()
        for _, step in self.job_steps("pull"):
            res, _path = self.job_result(str(step.get("job_id")))
            for bid in bundles_of(res):
                if bid in seen:
                    continue
                seen.add(bid)
                b = load_bundle(Path(root) / bid)
                if b is not None and b.capability in served:
                    self._served.append((bid, b, str(Path(root) / bid / "bundle.json")))
        return self._served

    def artifact(self, artifact_id: str) -> Optional[dict]:
        if self.store is None or not artifact_id:
            return None
        try:
            r = self.store.fetchone("SELECT id, kind, title, body, task_id, subtask_id, created_at "
                                    "FROM artifacts WHERE id = ?", (artifact_id,))
        except sqlite3.Error:
            return None
        return dict(r) if r else None

    def recipe_refs(self) -> dict[str, set]:
        """Recipe ids (-> versions) THIS run's records name: test_batch job
        items, gate subjects, decision rows, recipe_events of its gates."""
        refs: dict[str, set] = {}

        def add(rid, ver=None):
            if not rid or str(rid) in ("from_phase", "{recipe_id}"):
                return
            refs.setdefault(str(rid), set())
            if ver not in (None, "", "latest", "from_phase"):
                try:
                    refs[str(rid)].add(int(ver))
                except (TypeError, ValueError):
                    pass

        for _, r in self.job_steps("test_batch"):
            for it in self.job_args(r.get("job_id") or "").get("items") or []:
                add(it.get("recipe_id"), it.get("version"))
            res, _ = self.job_result(r.get("job_id") or "")
            for it in (res or {}).get("results") or []:
                add(it.get("recipe_id"), it.get("version"))
        for _, g in self.gates():
            add(g.get("subject_recipe_id"), g.get("subject_recipe_version"))
        for _, r in self.rows("recipe_decision_recorded"):
            add(r.get("recipe_id"), r.get("recipe_version"))
        if self.store is not None:
            try:
                for e in self.store.fetchall("SELECT recipe_id, version FROM recipe_events "
                                             "WHERE decision_ref LIKE ? AND recipe_id NOT LIKE "
                                             "'module:%'", (f"gate:{self.src.task_id}/%",)):
                    add(e["recipe_id"], e["version"])
            except sqlite3.Error:
                pass
        return refs

    def setup(self) -> list[tuple[str, Optional[list[dict]]]]:
        """(``recipes <id> v<n>``, its ``measured.setup`` or None) for every
        Recipe the run names, at the version it ended on."""
        if self.store is None:
            return []
        from okuro.ai_models import recipes as R

        out = []
        for rid, vers in sorted(self.recipe_refs().items()):
            ver = _final_version(self, rid, vers)
            try:
                rec = R.get(rid, ver, db=self.store) if ver is not None else \
                    R.get(rid, db=self.store)
            except Exception:  # noqa: BLE001 — an unreadable row records nothing
                rec = None
            if rec is not None:
                out.append((f"recipes {rid} v{rec['version']}", R.setup_records(rec)))
        return out


# --- a. research -------------------------------------------------------------------

_ARTIFACT_REF = (re.compile(r"ARTIFACT_ID:\s*([0-9a-f-]{36})"),
                 re.compile(r"\*\*Artifact:\*\*\s*`([0-9a-f-]{36})`"))


def _titled_research(run: Run) -> Optional[dict]:
    """The run's research report found by its title (a planned run's
    research step is an agent, not a ``research`` job — P4)."""
    if run.store is None:
        return None
    from okuro.orchestrator.onboarding_binding import RESEARCH_TITLE

    try:
        r = run.store.fetchone(
            "SELECT id, kind, title, body, task_id, subtask_id, created_at FROM artifacts "
            "WHERE task_id = ? AND kind = 'report' AND title LIKE ? "
            "ORDER BY created_at DESC LIMIT 1", (run.src.task_id, f"{RESEARCH_TITLE}%"))
    except sqlite3.Error:
        return None
    return dict(r) if r else None


def _research_report(run: Run, c: Check) -> tuple[Optional[dict], str]:
    """(report, evidence) — a research job step's report, else the run's
    report titled ``RESEARCH_TITLE``. Adds the deciding item when a job step
    names a report that is not there."""
    steps = run.job_steps("research")
    if steps:
        n, step = steps[0]
        done = run.job_done(step.get("job_id") or "")
        if done is None:
            c.add(False, f"research job {step.get('job_id')} never finished", run.L(n))
            return None, ""
        dn, drow = done
        outer = run.artifact(drow.get("artifact_id") or "")
        if outer is None:
            c.add(False, f"job step artifact {drow.get('artifact_id')} not in the store",
                  run.L(dn))
            return None, ""
        inner_id = next((m.group(1) for rx in _ARTIFACT_REF
                         for m in [rx.search(outer["body"] or "")] if m), None)
        rep = run.artifact(inner_id) if inner_id else None
        if rep is None or rep.get("kind") != "report":
            c.add(False, f"the research report artifact {inner_id or '(not named)'} is not a "
                         f"stored report", run.L(dn), f"artifact {outer['id']}")
            return None, ""
        return rep, run.L(dn)
    rep = _titled_research(run)
    return rep, ("artifacts task_id + title" if rep else "")


def check_research(run: Run) -> Check:
    c = _check("a")
    rep, ref = _research_report(run, c)
    if rep is None:
        return c
    c.add(True, f"report artifact {rep['id']} ({rep['title']})", ref, f"artifact {rep['id']}")
    lines = (rep.get("body") or "").splitlines()
    where = f"artifact {rep['id'][:8]}"

    def first(pred) -> Optional[int]:
        return next((i for i, ln in enumerate(lines, 1) if pred(ln)), None)

    def named(m: str) -> Optional[int]:
        return first(lambda ln: re.search(rf"(?<![a-z0-9]){re.escape(m)}", ln, re.I))

    declared = run.research_modes()
    for m in declared:
        i = named(m)
        c.add(i is not None, f"names declared mode {m}" if i else
              f"never names declared mode {m}", f"{where}:{i}" if i else where)
    if not declared:
        c.add(None, "no Recipe of the run declares a mode yet — nothing to match the report "
                    "against", "recipes")
    for m in run.request_modes():
        if m not in declared:
            c.add(None, f"the request's hint {m} is not declared — research decides",
                  "the request (hint)")
    lic = [i for i, ln in enumerate(lines, 1) if re.search(r"licen[cs]e", ln, re.I)]
    link = next((i for i in lic if "https://" in lines[i - 1]), None)
    disc = first(lambda ln: "not legal advice" in ln.lower())
    c.add(bool(lic) and link is not None and disc is not None,
          "licence with link and disclaimer" if (link and disc) else
          "licence " + ("without an https link" if link is None else "")
          + (" and " if link is None and disc is None else "")
          + ("without the 'not legal advice' disclaimer" if disc is None else ""),
          *(f"{where}:{i}" for i in (link, disc) if i))
    sized = [i for i, ln in enumerate(lines, 1) if _MODEL_FILE.search(ln)
             and (_GB.search(ln) or re.search(r"\|\s*\d+(?:\.\d+)?\s*\|", ln)
                  or re.search(r"\d+(?:\.\d+)?\s*MB\b", ln))]
    c.add(bool(sized), f"{len(sized)} line(s) name a model file with its size" if sized
          else "no model file is named with a size", *(f"{where}:{i}" for i in sized[:4]))
    return c


# --- b. consent --------------------------------------------------------------------

def _consent_gates(run: Run) -> list[tuple[int, dict]]:
    return [(p, g) for p, g in run.gates()
            if g.get("invariant") == CONSENT or str(g.get("id") or "").startswith("gate-consent")]


def _pull_bytes(run: Run) -> dict[str, tuple[Optional[int], str]]:
    """subtask id -> (result bytes, job id) of every pull step."""
    out = {}
    for _, r in run.job_steps("pull"):
        res, _ = run.job_result(r.get("job_id") or "")
        out[str(r.get("subtask"))] = ((res or {}).get("bytes"), str(r.get("job_id")))
    return out


def check_consent(run: Run) -> Check:
    c = _check("b")
    gates = _consent_gates(run)
    # W6: a model service's install is a download too (service_install)
    pulls = run.job_steps("pull") + run.job_steps("service_install")
    for p, g in gates:
        if g.get("status") != "resolved":
            c.add(None, f"{g.get('id')} (phase {p}) {g.get('status')} — not an answer",
                  f"plan.yaml phase {p}")
    resolved = [(p, g) for p, g in gates if g.get("status") == "resolved"]
    if not resolved:
        if pulls:
            c.add(False, f"{len(pulls)} pull step(s) ran but no download question was answered",
                  *(run.L(n) for n, _ in pulls))
        return c
    pre = run.task.get("pre_consent") or {}
    bytes_of = _pull_bytes(run)
    catalogs: set = set()
    for p, g in resolved:
        gid = g.get("id")
        d = run.decision(gid, p)
        ref = f"task.yaml adrs[{gid}]"
        who = d.get("actor") or g.get("resolved_by")
        if not d:
            c.add(False, f"{gid}: answered ({g.get('selected_option_id')}) but no decision record "
                         f"names who answered", f"plan.yaml phase {p}")
        elif who != "owner" or "autopilot" in str(d.get("via") or "").lower():
            c.add(False, f"{gid}: answered by {who or '?'} via {d.get('via') or d.get('surface')} "
                         f"— not the owner", ref)
        else:
            c.add(True, f"{gid}: the owner answered {d.get('option')} on {d.get('surface')} at "
                        f"{d.get('at')}", ref)
        parts = d.get("parts") or []
        for part in parts:
            catalogs.add((part.get("subject") or {}).get("catalog_id"))
        if str(d.get("via") or "") == "pre-consent":
            total = sum(float(x.get("size_gb") or 0) for x in parts)
            cap = float(pre.get("budget_gb") or 0)
            c.add(cap >= total > 0, f"{gid}: covered by the Try permission {pre.get('id')} — cap "
                                    f"{cap} GB for {total:.2f} GB", ref, "task.yaml pre_consent")
            continue
        text = f"{g.get('prompt') or ''}\n{g.get('selected_label') or ''}"
        unknown = re.search(r"size:\s*unknown", text, re.I)
        figures = {float(x) for x in _GB.findall(text)}
        missing = [x for x in parts if x.get("size_gb") is not None
                   and round(float(x["size_gb"]), 2) not in {round(f, 2) for f in figures}]
        if not figures:
            c.add(False, f"{gid}: the question states no size in GB", f"plan.yaml phase {p}")
        elif unknown or missing:
            c.add(False, f"{gid}: " + ("its size line says 'Size: unknown'" if unknown else "")
                  + ("; " if unknown and missing else "")
                  + (f"parts without their GB in the question: "
                     + ", ".join(f"{x.get('subtask_id')} {x.get('size_gb')} GB" for x in missing)
                     if missing else ""), f"plan.yaml phase {p}", ref)
        else:
            c.add(True, f"{gid}: states " + ", ".join(f"{f:g} GB" for f in sorted(figures)),
                  f"plan.yaml phase {p}")
        for part in parts:
            got, job = bytes_of.get(str(part.get("subtask_id")), (None, ""))
            if got and part.get("size_gb") is not None:
                diff = abs(got / 1e9 - float(part["size_gb"]))
                c.add(diff <= max(0.02, 0.01 * float(part["size_gb"])),
                      f"{gid} part {part.get('subtask_id')}: asked {part['size_gb']} GB, the pull "
                      f"wrote {got / 1e9:.2f} GB (decimal)", ref, f"job {job} result bytes={got}")
    for _, r in pulls:
        res, _ = run.job_result(r.get("job_id") or "")
        if res and res.get("catalog_id"):
            catalogs.add(res["catalog_id"])
    evidence = list((pre.get("licence_evidence") or []) if pre.get("given_by") == "owner" else [])
    for p, g in resolved:
        evidence += run.decision(g.get("id"), p).get("licence_evidence") or []
    for cat in sorted(x for x in catalogs if x):
        ev = next((e for e in evidence if e.get("catalog_id") == cat
                   and "owner" in str(e.get("accepted_by") or "")), None)
        c.add(ev is not None, f"licence of {cat}: " + (f"accepted by {ev['accepted_by']} at "
                                                       f"{ev.get('accepted_at')} ({ev.get('acceptance_id')})"
                                                       if ev else "no owner licence evidence"),
              "task.yaml pre_consent / adrs licence_evidence")
    return c


# --- c. download -------------------------------------------------------------------

def _on_disk(dest: Path, name: str) -> list[Path]:
    if not dest.is_dir():
        return []
    return [p for p in dest.rglob(name) if p.is_file()]


def _landed_at(dest: Path, name: str) -> str:
    """Where a pulled file is: ``dest/name`` (``name`` relative to the
    destination — the pull result's ``landed``), else — a result that names
    base names only, while the source kept its folders (a Hugging Face repo
    path) — the one file of that name under ``dest``."""
    f = dest / name
    if f.exists():
        return str(f)
    hits = _on_disk(dest, Path(name).name)
    return str(hits[0]) if len(hits) == 1 else str(f)


def _completed(res: dict) -> bool:
    """A pull attempt that ended done: exit 0 (the work entry writes it), or
    — a result without an exit code — no error of its own."""
    rc = res.get("exit_code")
    return rc == 0 if rc is not None else not (res.get("error") or res.get("refused"))


def _judge_failed_attempt(run: Run, c: Check, tag: str, job: str, res: dict, path: str) -> None:
    """A pull attempt that failed (or was skipped) downloaded nothing it
    keeps as the model, so it is judged on what it CAN have done: nothing
    landed by its own record, and its byte cap not passed. Bytes, disk and
    progress are a completed pull's questions (todo b3fd8f28: three refusals
    and two 403s of the Krea run were failed as "no byte count")."""
    over = res.get("over_cap") or {}
    landed = [f for f in (res.get("landed") or res.get("files") or [])
              if Path(str(f)).name not in _AUX_FILES and not str(f).endswith(".metadata")]
    what = "skipped" if res.get("skipped") else "failed attempt"
    why = str(res.get("skipped") or res.get("error_reason") or res.get("refused")
              or res.get("error") or res.get("summary") or "")[:140]
    if landed:
        c.add(False, f"{tag}: a failed attempt that records landed files: "
                     f"{', '.join(map(str, landed[:5]))}", path)
    else:
        c.add(True, f"{tag}: {what} — nothing landed" + (f" ({why})" if why else ""), path)
    written = over.get("written_bytes")
    if written:
        c.add(None, f"{tag}: {written} bytes written and kept (a partial file, stopped at the "
                    f"cap)", path)
    cap = run.job_args(job).get("max_bytes")
    if cap is None:
        if over:
            c.add(not over.get("passed"), f"{tag}: stopped at a cap of {over.get('cap_bytes')} "
                  f"bytes" + (" — and passed the cap" if over.get("passed") else ""), path)
        return
    passed = bool(over.get("passed")) or (written is not None and int(written) > int(cap))
    c.add(not passed, f"{tag}: {what} — cap {cap} bytes "
          + (f"passed the cap ({written} bytes written)" if passed else "not passed"),
          f"jobs {job} args", path)


def check_download(run: Run) -> Check:
    c = _check("c")
    for n, step in run.job_steps("pull"):
        job = str(step.get("job_id"))
        res, path = run.job_result(job)
        tag = f"pull {step.get('subtask')} (job {job})"
        if res is None:
            c.add(False, f"{tag}: no result file", run.L(n), path)
            continue
        if not _completed(res) or res.get("skipped"):
            _judge_failed_attempt(run, c, tag, job, res, path)
            continue
        names = [f for f in res.get("files") or [] if f not in _AUX_FILES
                 and not f.endswith(".metadata")]
        dest = Path(res.get("dest") or "/nonexistent")
        found = {nm: _on_disk(dest, nm) for nm in names}
        disk = sum(p.stat().st_size for ps in found.values() for p in ps[:1])
        absent = [nm for nm, ps in found.items() if not ps]
        got = res.get("bytes")
        if got is None:
            c.add(False, f"{tag}: the result records no byte count", path)
        elif absent:
            c.add(False, f"{tag}: result {got} bytes; not on disk now: {', '.join(absent)}",
                  path, str(dest))
        else:
            c.add(disk == int(got), f"{tag}: result {got} bytes, on disk {disk} bytes", path,
                  str(dest))
        done = run.job_done(job)
        done_at = _utc(done[1].get("ts")) if done else None
        prog = [an for an, r in run.activity if r.get("job_id") == job
                and (r.get("type") == "job_progress" or (r.get("type") == "job_state"
                                                         and r.get("progress")))
                and (done_at is None or (_utc(r.get("ts")) or done_at) < done_at)]
        states = [an for an, r in run.activity if r.get("job_id") == job]
        c.add(bool(prog), f"{tag}: {len(prog)} progress row(s) while running"
              + ("" if prog else f" ({len(states)} state row(s), none with progress)"),
              *(run.A(a) for a in (prog or states)[:3]))
        cap = run.job_args(job).get("max_bytes")
        if cap is None:
            c.add(None, f"{tag}: no byte cap in the job's args", f"jobs {job} args")
        else:
            over = res.get("over_cap") or {}
            written = over.get("written_bytes", got)
            c.add(written is not None and int(written) <= int(cap) and not over.get("passed"),
                  f"{tag}: cap {cap} bytes, written {written}", f"jobs {job} args", path)
    return c


# --- i. setup (W6 installs + the recorded runtime changes) ------------------------

#: A shell command that downloads: pip, docker, Hugging Face, git, wget/curl.
_DOWNLOAD_CMD = re.compile(
    r"\b(?:pip3?|uv\s+pip|python3?\s+-m\s+pip)\s+(?:install|download)\b"
    r"|\bdocker\s+(?:image\s+)?pull\b|\bdocker\s+compose\s+(?:pull|up)\b|\bdocker\s+run\b[^|;&\n]*--pull\b"
    r"|\b(?:huggingface-cli|hf)\s+download\b|\b(?:snapshot_download|hf_hub_download)\b"
    r"|\bgit\s+(?:clone|lfs\s+(?:pull|fetch))\b|\bwget\s"
    r"|\bcurl\b[^|;&\n]*\s(?:-o|-O|--output|--remote-name)\b", re.I)


#: a literal URL in a shell command (its host is the destination)
_URL = re.compile(r"\b(?:https?|ftp)://[^\s'\"|;&)<>`]+", re.I)
#: curl / wget writing to a target: ``-o x`` / ``-O x`` / ``--output x`` / ``--output-document=x``
_OUT_TARGET = re.compile(r"(?:^|\s)(?:-o|-O|--output|--output-document)(?:\s+|=)(\S+)")
_NOWHERE = ("/dev/null", "'/dev/null'", '"/dev/null"')


def _loopback(host: str) -> bool:
    """This computer by okuro.net.loopback, plus what a command run HERE also
    reaches locally: the listen-all address and the local-only names."""
    import ipaddress

    from okuro.net.loopback import is_loopback

    h = (host or "").strip("[]").lower()
    if h in ("ip6-localhost", "ip6-loopback") or h.endswith(".localhost") or is_loopback(h):
        return True
    try:
        return ipaddress.ip_address(h).is_unspecified
    except ValueError:
        return False


def _shell_download(text: str, m: "re.Match") -> Optional[str]:
    """Where a matched shell download reads from — None when it is NOT a
    download: a fetch whose every URL is on this machine (loopback), or one
    that lands nothing (``-o /dev/null``). A package / image / repo tool (pip,
    docker, hf, git) reaches outside by what it is. A fetch with no literal
    URL cannot be judged by its destination and stays a download."""
    frag = m.group(0).strip()
    if not re.match(r"(?:curl|wget)\b", frag, re.I):
        return "outside this machine"
    seg = re.split(r"[\n|;&]", text[m.start():], maxsplit=1)[0]
    targets = [t for t in _OUT_TARGET.findall(seg)]
    if targets and all(t in _NOWHERE for t in targets):
        return None                                   # lands nothing
    from urllib.parse import urlsplit

    hosts = []
    for u in _URL.findall(seg):
        try:
            hosts.append(urlsplit(u).hostname or "")
        except ValueError:
            hosts.append("")
    if not hosts:
        return "destination not readable (no literal URL)"
    outside = sorted({h for h in hosts if not _loopback(h)})
    return ", ".join(h or "?" for h in outside) if outside else None


def _git_out(path: Path, *args: str) -> str:
    """What ``git -C path <args>`` prints, "" when it fails."""
    try:
        r = subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True,
                           timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def _real(path: str) -> str:
    return os.path.realpath(os.path.expanduser(str(path)))


def _search_dirs(run: Run):
    """The runtime's search dirs, or None when the audit has no runtime home."""
    if run.src.comfy_home is None:
        return None
    from okuro.ai_models.placement import search_dirs

    return search_dirs(Path(run.src.comfy_home))


def _check_record(c: Check, ref: str, item: dict, dirs) -> None:
    """One ``measured.setup`` item against the disk as it is now."""
    from okuro.orchestrator.authority import _pack_repo

    kind, path = item.get("kind"), str(item.get("path") or "")
    if kind == "node_pack":
        p, repo, commit = Path(path), str(item.get("repo")), str(item.get("commit"))
        tag = f"node pack {_pack_repo(repo)} @ {commit[:12]} at {p}"
        if not (p / ".git").exists():
            c.add(False, f"{tag}: {p} is not a git checkout", ref)
            return
        head, origin = _git_out(p, "rev-parse", "HEAD"), _git_out(p, "remote", "get-url", "origin")
        bad = []
        if not head or not head.startswith(commit):
            bad.append(f"{p} is at {head[:12] or '?'}, the record says {commit[:12]}")
        if _pack_repo(origin) != _pack_repo(repo):
            bad.append(f"its origin is {origin or 'not set'}, the record says {repo}")
        c.add(not bad, tag + (": " + "; ".join(bad) if bad else ""), ref)
    elif kind == "file":
        sd = str(item.get("search_dir"))
        if not os.path.isfile(path):
            c.add(False, f"file {path} is not on disk"
                  + (" (a link to nowhere)" if os.path.islink(path) else ""), ref)
        elif dirs is None:
            c.add(True, f"file {path} on disk", ref)
            c.add(None, f"search dir {sd} not judged — no runtime home", ref)
        else:
            hit = next((d for d in dirs if os.path.normpath(d.path) == os.path.normpath(sd)), None)
            c.add(hit is not None, f"file {path} in search dir {sd} ({hit.folder})" if hit else
                  f"file {path}: {sd} is not a folder the runtime reads ({len(dirs)} search "
                  f"dir(s) in its folder map)", ref)
    elif kind == "unit":
        c.add(os.path.isfile(path), f"unit {path} on disk" if os.path.isfile(path)
              else f"unit {path} is not on disk", ref)


def _check_setup_records(run: Run, c: Check) -> None:
    """Setup (todo a3ad1437): every record holds on disk; every change the
    run's own records prove has a record."""
    from okuro.ai_models.placement import search_dir_of
    from okuro.orchestrator.authority import _pack_repo

    dirs = _search_dirs(run)
    recipes = run.setup()
    records: list[tuple[str, dict]] = []
    for tag, items in recipes:
        if items is None:
            c.add(False, f"{tag} carries no setup record (measured.setup) — [] when the run "
                         f"changed nothing on the runtime", tag)
        elif not items:
            c.add(None, f"{tag} records no runtime change (measured.setup: [])", tag)
        records += [(f"{tag} measured.setup[{n}]", it) for n, it in enumerate(items or [])]
    for ref, item in records:
        _check_record(c, ref, item, dirs)
    files = {_real(it["path"]) for _, it in records if it.get("kind") == "file"}
    packs = [it for _, it in records if it.get("kind") == "node_pack"]
    repos = {_pack_repo(it.get("repo")) for it in packs}
    pack_dirs = {_real(it["path"]) for it in packs}
    missing = 0
    seen_dirs: set[str] = set()
    for _, step in run.job_steps("pull"):
        job = str(step.get("job_id"))
        res, path = run.job_result(job)
        if not res:
            continue                                   # check c says so
        tag = f"pull {step.get('subtask')} (job {job})"
        dest = res.get("dest")
        for name in (res.get("landed") or res.get("files") or []) if dest else []:
            if Path(name).name in _AUX_FILES or name.endswith(".metadata"):
                continue
            f = _landed_at(Path(str(dest)), name)
            sd = search_dir_of(f, None, dirs) if dirs is not None else None
            if dirs is None:
                c.add(None, f"{tag} placed {f} — search dirs not judged, no runtime home", path)
            elif sd is None:
                c.add(None, f"{tag} placed {f} — not in a runtime search dir, no setup record "
                            f"is due", path)
            elif _real(f) not in files:
                missing += 1
                c.add(False, f"{tag} placed {f} in search dir {sd.path} — no setup record "
                             f"names it", path)
        nodes = res.get("nodes") if isinstance(res.get("nodes"), dict) else {}
        for pk in nodes.get("packs") or []:
            repo = _pack_repo(pk.get("repo"))
            where = (_real(os.path.join(nodes["home"], "custom_nodes", pk["name"]))
                     if nodes.get("home") and pk.get("name") else "")
            seen_dirs.add(where)
            if repo in repos or (where and where in pack_dirs):
                continue
            missing += 1
            c.add(False, f"{tag} installed node pack {repo} @ {str(pk.get('commit') or '?')[:12]}"
                         f" — no setup record names it", path)
    cn = Path(run.src.comfy_home) / "custom_nodes" if run.src.comfy_home else None
    for d in sorted(cn.iterdir()) if cn is not None and cn.is_dir() else []:
        head = d / ".git" / "HEAD"
        try:
            at = datetime.fromtimestamp(head.stat().st_mtime, tz=timezone.utc)
        except OSError:
            continue
        if not run.in_window(at) or _real(str(d)) in pack_dirs | seen_dirs:
            continue
        origin = _git_out(d, "remote", "get-url", "origin")
        if origin and _pack_repo(origin) in repos:
            continue
        missing += 1
        c.add(False, f"custom node pack {d} was cloned or checked out during the run "
                     f"(.git/HEAD {_z(at)}) — no setup record names it", str(head))
    if missing and not recipes:
        c.add(None, "no Recipe of the run records its setup (measured.setup)", "recipes")


def check_setup(run: Run) -> Check:
    c = _check("i")
    # judged by destination and by what lands, never by the text alone
    # (todo b3fd8f28: "curl -s -o" reading ComfyUI's /object_info on loopback
    # was failed as a download three times)
    outside: list = []
    local: list = []
    for an, r in run.activity:
        if r.get("type") != "tool_use" or r.get("name") != "Bash":
            continue
        text = str(r.get("preview") or "")
        hits = [(m, _shell_download(text, m)) for m in _DOWNLOAD_CMD.finditer(text)]
        if not hits:
            continue
        reached = [(m, where) for m, where in hits if where is not None]
        if not reached:
            local.append(an)
            continue
        outside.append(an)
        m, where = reached[0]
        c.add(False, f"subtask {r.get('subtask_id')} downloaded outside pull / service_install: "
                     f"{m.group(0).strip()!r} in its shell — from {where}", run.A(an))
    if local:
        c.add(None, f"{len(local)} shell fetch(es) read this machine (loopback) or landed "
                    f"nothing — not downloads", *(run.A(a) for a in local[:3]))
    steps = run.job_steps("service_install")
    for n, step in steps:
        job = str(step.get("job_id"))
        res, path = run.job_result(job)
        tag = f"service_install {step.get('subtask')} (job {job})"
        if res is None:
            c.add(False, f"{tag}: no result file", run.L(n), path)
            continue
        got = res.get("bytes")
        c.add(got is not None, f"{tag}: {res.get('service')} — {got} bytes measured "
                               f"({len(res.get('steps') or [])} step(s))" if got is not None
              else f"{tag}: the result records no measured bytes", path)
        cap = run.job_args(job).get("max_bytes")
        if cap is None:
            c.add(False, f"{tag}: ran without a byte cap", f"jobs {job} args")
        else:
            over = res.get("over_cap") or {}
            written = over.get("written_bytes", got)
            c.add(written is not None and int(written) <= int(cap) and not over.get("passed"),
                  f"{tag}: cap {cap} bytes, written {written}"
                  + (" — stopped at the cap, the owner is asked again" if over else ""),
                  f"jobs {job} args", path)
    if not outside and (steps or run.activity):
        c.add(True, "no agent shell downloaded anything outside a consented job",
              ".activity.jsonl")
    _check_setup_records(run, c)
    return c


# --- d. Recipe ---------------------------------------------------------------------

def _final_version(run: Run, rid: str, versions: set) -> Optional[int]:
    """The version the run ended on: the one its make-live gate named, else
    the newest version its tests ran, else the newest version in the store."""
    for _, g in run.gates():
        if g.get("subject_recipe_id") == rid and str(g.get("subject_recipe_version") or "").isdigit():
            return int(g["subject_recipe_version"])
    if versions:
        return max(versions)
    return None


def check_recipe(run: Run) -> Check:
    c = _check("d")
    from okuro.ai_models import recipes as R

    refs = run.recipe_refs()
    if not refs or run.store is None:
        return _served_note(run, c)
    for rid, vers in sorted(refs.items()):
        ver = _final_version(run, rid, vers)
        rec = R.get(rid, ver, db=run.store) if ver is not None else R.get(rid, db=run.store)
        if rec is None:
            c.add(False, f"{rid} v{ver} is not in the Recipe store", "recipes")
            continue
        ref = f"recipes {rid} v{rec['version']}"
        declared = R.declared_modes(rec, db=run.store)
        problems = R.mode_problems(rec, db=run.store)
        if rec.get("runner") in R.DATA_RUNNERS:
            noun = "request" if rec.get("runner") == "runtime-http" else "graph"
            shas = {m: R.artefact_sha256(rec, m, db=run.store) for m in declared}
            shared = len(declared) > 1 and len(set(shas.values())) < len(declared)
            c.add(not problems and not shared and bool(declared),
                  f"{rid} v{rec['version']}: " + ("; ".join(problems.values()) if problems else
                                                  f"one {noun} serves {', '.join(declared)}"
                                                  if shared else f"{noun}s " + ", ".join(
                                                      f"{m} {str(s)[:12]}" for m, s in shas.items())),
                  ref)
        else:
            c.add(None, f"{rid} v{rec['version']}: runner {rec.get('runner')} (no stored graph)", ref)
        cov = R.coverage(rid, int(rec["version"]), db=run.store)
        c.add(not cov["missing"], f"{rid} v{rec['version']}: " + (
            "proven " + ", ".join(f"{m} by {p['run']} ({p['proof']})" for m, p in cov["proven"].items())
            if not cov["missing"] else cov["refusal"]), ref, f"recipe_test_runs x{cov['runs']}")
        if rec.get("runner") == "comfy-graph":
            for m, dv in R.dry_validation(rec, db=run.store).items():
                state = dv["state"]
                c.add(state == R.DRY_OK, f"{rid} v{rec['version']} {m}: dry validation "
                      + {R.DRY_OK: f"passed against {dv.get('schema')} at {dv.get('at')}",
                         R.DRY_FAILED: f"FAILED against {dv.get('schema')}: "
                                       + "; ".join(dv.get("problems") or ["no problems named"]),
                         R.DRY_STALE: "recorded for another graph than the one this mode runs",
                         R.DRY_MISSING: "not recorded (measured.dry_validation)"}[state],
                      f"{ref} measured.dry_validation")
        c.add(rec["status"] in (R.TESTED, R.LIVE), f"{rid} v{rec['version']}: status {rec['status']}",
              ref)
        asked = [m for m in run.request_modes() if m not in declared]
        if asked:
            c.add(None, f"{rid} v{rec['version']}: the request's hint {', '.join(asked)} not "
                        f"declared (declares {', '.join(declared) or 'none'})", ref,
                  "the request (hint)")
    return c


# --- e. tests ----------------------------------------------------------------------

def _lease_for(run: Run, at: Optional[datetime]) -> Optional[dict]:
    """A ComfyUI GPU lease whose life covers ``at`` (inference.db leases)."""
    if run.leases is None or at is None:
        return None
    t = at.timestamp()
    try:
        r = run.leases.fetchone(
            "SELECT lease_id, gpu_index, caller, created_at, heartbeat_at, ttl_s FROM leases "
            "WHERE (caller LIKE 'comfy:%' OR caller LIKE 'runtime:comfyui%') "
            "AND created_at <= ? AND heartbeat_at + ttl_s >= ? ORDER BY created_at DESC LIMIT 1",
            (t, t))
    except sqlite3.Error:
        return None
    return dict(r) if r else None


def check_tests(run: Run) -> Check:
    c = _check("e")
    steps = run.job_steps("test_batch")
    if not steps:
        return _served_note(run, c)
    seen = {"quick": 0, "best": 0}
    for n, step in steps:
        job = str(step.get("job_id"))
        res, path = run.job_result(job)
        tag = f"test_batch {step.get('subtask')} (job {job})"
        if not res or not res.get("results"):
            row = run.job_row(job) or {}
            c.add(None, f"{tag}: no results ({row.get('state')}: {row.get('reason') or '—'})",
                  run.L(n), path)
            continue
        results = res["results"]
        quals = sorted({str(x.get("quality")) for x in results})
        for q in quals:
            seen[q] = seen.get(q, 0) + 1
        assets = [a for x in results for a in x.get("asset_ids") or []]
        leased, unleased = [], []
        for a in assets:
            got = run_results.query("SELECT id, created_at FROM assets WHERE id = ?", (a,),
                                    db=run.store) if run.store else []
            row = got[0] if got else None
            lease = _lease_for(run, _utc(row["created_at"]) if row else None)
            (leased if lease else unleased).append((a, lease))
        c.add(not unleased and bool(assets),
              f"{tag}: {len(assets)} result(s) {'/'.join(quals)}, {len(leased)} under a GPU lease"
              + (f"; none for {', '.join(a[:8] for a, _ in unleased)}" if unleased else ""),
              path, *sorted({f"lease {l['lease_id']} gpu{l['gpu_index']} {l['caller']}"
                             for _, l in leased if l}))
        linked = []
        if run.store is not None and res.get("batch"):
            linked = run.store.fetchall("SELECT id, recipe_id, version FROM recipe_test_runs "
                                        "WHERE batch = ?", (res["batch"],))
        c.add(bool(linked), f"{tag}: batch {res.get('batch')} linked to "
              + (", ".join(f"{r['recipe_id']} v{r['version']} ({r['id']})" for r in linked)
                 if linked else "no Recipe version"), "recipe_test_runs")
    for q in ("quick", "best"):
        c.add(seen.get(q, 0) > 0, f"{q.capitalize()} batch with results: {seen.get(q, 0)}",
              *(run.L(n) for n, _ in steps))
    return c


# --- f. go-live --------------------------------------------------------------------

def _live_gates(run: Run) -> list[tuple[int, dict]]:
    return [(p, g) for p, g in run.gates()
            if g.get("invariant") == MAKE_LIVE
            or any(o.get("sets_recipe_live") for o in g.get("options") or [])]


def _recipe_answers(run: Run, g: dict, phase_id=None) -> Optional[list[dict]]:
    """A make-live question asked PER RECIPE (orchestrator.golive): one entry
    per Recipe answer, as the run STORED it — the gate's ``recipe_answers``
    and each answer's own decision record (ADR ``recipe_question``). The
    Recipe named is the decision record's (``decision.recipe``, else the
    ADR's subject), else the answer's. None = an ordinary question (one
    subject on the gate itself). The gate's own subject stays ``from_phase``
    by design: the binding is per answer."""
    from okuro.orchestrator.gate_identity import adrs_of

    gid = g.get("id")
    adrs = [a for a in adrs_of(run.task, gid, phase_id, plan=run.plan)
            if a.get("recipe_question")]
    entries = [e for e in g.get("recipe_answers") or [] if isinstance(e, dict)]
    if not entries and not adrs:
        return None
    out: list[dict] = []
    seen: set = set()
    for e in entries or [{"id": a["recipe_question"]} for a in adrs]:
        qid = str(e.get("id") or "")
        if qid in seen:
            continue
        seen.add(qid)
        adr = next((a for a in reversed(adrs) if a.get("recipe_question") == qid), {})
        d = adr.get("decision") if isinstance(adr.get("decision"), dict) else {}
        rec = d.get("recipe") if isinstance(d.get("recipe"), dict) else {}
        rid = rec.get("recipe_id") or adr.get("subject_recipe_id") or e.get("recipe_id")
        ver = rec.get("version") or adr.get("subject_recipe_version") or e.get("version")
        out.append({"id": qid, "recipe_id": str(rid or ""), "version": str(ver or ""),
                    "answer": str(adr.get("selected_option_id") or e.get("answer") or ""),
                    "decision": dict(d), "adr": adr})
    return out


def _judge_live(c: "Check", run: Run, gid: str, rid, ver: str, d: dict, where: str,
                at_fallback=None, *, key: str = "") -> None:
    """The Recipe version an owner's make-live answer named: stored, live,
    its set_live event names this gate and comes after the answer. ``key`` =
    the gate's ``gate_identity.gate_key`` (what its answer's effect named;
    default the gate id)."""
    from okuro.ai_models import recipes as R

    rec = R.get(rid, int(ver), db=run.store) if (run.store and rid and ver.isdigit()) else None
    if rec is None:
        c.add(False, f"{gid}: names {rid} v{ver or '?'} — not a stored version", where)
        return
    answered = _utc(d.get("at") or at_fallback)
    live_at = _utc(rec.get("live_at"))
    # Exact: a re-plan renames a reused gate id to <id>-<n> (gate_identity),
    # a prefix extension — "gate:<task>/A-2" is not A's event.
    ev = [e for e in R.events(rid, kind="set_live", db=run.store)
          if e["version"] == rec["version"]
          and str(e.get("decision_ref") or "") == f"gate:{run.src.task_id}/{key or gid}"]
    is_live = rec["status"] == R.LIVE
    c.add(is_live, f"{rid} v{rec['version']}: status {rec['status']}", f"recipes {rid}")
    c.add(bool(ev) and bool(answered) and (live_at is None or live_at >= answered - timedelta(seconds=5)),
          f"{rid} v{rec['version']}: " + (f"set_live event {ev[0]['id']} at {ev[0]['created_at']} by "
                                           f"{ev[0]['actor']}, live_at {rec.get('live_at')}, answer "
                                           f"{_z(answered)}" if ev else
                                           "no set_live event names this gate"),
          f"recipe_events {rid}")


def _judge_answer(c: "Check", gid: str, d: dict, where: str) -> None:
    if not d:
        c.add(False, f"{gid}: answered make-live but no decision record names who answered",
              where)
    else:
        c.add(d.get("actor") == "owner" and "autopilot" not in str(d.get("via") or ""),
              f"{gid}: answered by {d.get('actor')} on {d.get('surface')} at {d.get('at')}",
              where)


def check_go_live(run: Run) -> Check:
    c = _check("f")

    from okuro.orchestrator.gate_identity import gate_key

    for p, g in _live_gates(run):
        gid = g.get("id")
        key = gate_key(run.plan, {"id": p, "decision_gate": g})
        if g.get("status") != "resolved":
            c.add(None, f"{gid} (phase {p}) {g.get('status')}", f"plan.yaml phase {p}")
            continue
        answers = _recipe_answers(run, g, p)
        if answers is not None:
            # Go-live per Recipe: each answer is its own decision record.
            for a in answers:
                where = f"task.yaml adrs[{gid} {a['id']}]"
                if a["answer"] != "live":
                    c.add(None, f"{a['recipe_id']} v{a['version']}: answered "
                                f"{a['answer'] or '—'} — it does not go live", where)
                    continue
                _judge_answer(c, gid, a["decision"], where)
                _judge_live(c, run, gid, a["recipe_id"], a["version"], a["decision"], where,
                            at_fallback=g.get("resolved_at"), key=key)
            continue
        opt = next((o for o in g.get("options") or [] if o.get("id") == g.get("selected_option_id")),
                   {})
        if not opt.get("sets_recipe_live"):
            c.add(None, f"{gid}: the answer was {g.get('selected_option_id')} — nothing goes live",
                  f"plan.yaml phase {p}")
            continue
        d = run.decision(gid, p)
        _judge_answer(c, gid, d, f"task.yaml adrs[{gid}]")
        rid, ver = g.get("subject_recipe_id"), str(g.get("subject_recipe_version") or "")
        _judge_live(c, run, gid, rid, ver, d, f"plan.yaml phase {p}",
                    at_fallback=g.get("resolved_at"), key=key)
    return _served_note(run, c)


# --- g. Make -----------------------------------------------------------------------

def _live_versions(run: Run, g: dict, phase_id=None) -> list[tuple[str, str]]:
    """(Recipe id, version) a resolved make-live question made live, from
    the stored records (per-Recipe answers, else the gate's subject)."""
    answers = _recipe_answers(run, g, phase_id)
    if answers is not None:
        return [(a["recipe_id"], a["version"]) for a in answers if a["answer"] == "live"]
    return [(g.get("subject_recipe_id"), str(g.get("subject_recipe_version") or ""))]


def check_make(run: Run) -> Check:
    c = _check("g")
    from okuro.ai_models import recipes as R

    if run.store is None:
        return _served_note(run, c)
    for p, g in _live_gates(run):
        if g.get("status") != "resolved":
            continue
        for rid, ver in _live_versions(run, g, p):
            if not (rid and ver.isdigit()):
                continue
            rec = R.get(rid, int(ver), db=run.store)
            if rec is None or rec["status"] != R.LIVE:
                continue
            live_at = rec.get("live_at") or ""
            for m in R.declared_modes(rec, db=run.store):
                rows = run_results.query(
                    "SELECT id, created_at FROM assets WHERE json_extract(meta, '$.run.recipe_id') = ? "
                    "AND json_extract(meta, '$.run.recipe_version') = ? AND created_at >= ? AND "
                    "COALESCE(json_extract(meta, '$.run.pinned'), 0) IN (0, 'false') AND "
                    "(json_extract(meta, '$.run.mode') = ? OR json_extract(meta, '$.run.mode') IS NULL)"
                    " ORDER BY created_at LIMIT 3", (rid, int(ver), live_at, m), db=run.store)
                if rows:
                    c.add(True, f"{rid} v{ver} mode {m}: Made " + ", ".join(
                        f"{r['id']} ({r['created_at']})" for r in rows), "assets meta.run")
                else:
                    c.add(None, f"{rid} v{ver} mode {m}: no Make run after go-live ({live_at}) yet",
                          "assets meta.run")
    return _served_note(run, c)


# --- h. integrity ------------------------------------------------------------------

def _git_commits(run: Run) -> list[dict]:
    repo = run.src.repo
    if repo is None or not run.start or not run.end:
        return []
    try:
        out = subprocess.run(
            ["git", "-C", str(repo), "log", "--all", f"--since={_z(run.start)}",
             f"--until={_z(run.end + timedelta(minutes=15))}", "--format=%H%x1f%cI%x1f%s"],
            capture_output=True, text=True, timeout=60, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    rows = []
    for line in out.splitlines():
        sha, at, subj = (line.split("\x1f") + ["", "", ""])[:3]
        rows.append({"sha": sha, "at": _utc(at), "subject": subj})
    return rows


def _deploys(run: Run) -> list[tuple[int, datetime, str, str]]:
    path = run.src.deploy_log
    out = []
    if path is None or not path.is_file() or not run.start or not run.end:
        return out
    with path.open(encoding="utf-8", errors="replace") as fh:
        for n, line in enumerate(fh, 1):
            if " deploy " not in line:
                continue
            m = _DEPLOY.match(line.rstrip("\n"))
            if not m or m.group(3).startswith(("done", "PARTIAL")):
                continue
            at = _local(m.group(1))
            if run.in_window(at):
                out.append((n, at, m.group(2), m.group(3)))
    return out


#: Where a merge records the owner's go for it (owner decision 2026-10-18,
#: memory 4dc5f466): a trailer of the deployed commit, or — for a commit
#: already on main — a note in this ref (``git notes --ref=owner-go add``).
OWNER_GO_TRAILER = "Owner-go"
OWNER_GO_NOTES = "owner-go"


def _owner_go(run: Run, sha: str) -> Optional[tuple[str, str]]:
    """``(the go as recorded, where)`` for the deployed commit ``sha``, else
    None. Read from git only — never from a chat or a progress line."""
    repo = run.src.repo
    if repo is None or not sha:
        return None
    full = _git_out(repo, "rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}")
    if not full:
        return None
    said = _git_out(repo, "log", "-1",
                    f"--format=%(trailers:key={OWNER_GO_TRAILER},valueonly,separator=%x20)", full)
    if said:
        return said, f"git {full[:9]} trailer {OWNER_GO_TRAILER}"
    said = _git_out(repo, "notes", f"--ref={OWNER_GO_NOTES}", "show", full)
    if said:
        return said, f"git notes refs/notes/{OWNER_GO_NOTES} {full[:9]}"
    return None


@dataclass
class _Park:
    start: Optional[datetime]
    line: int
    step: str
    end: Optional[datetime] = None

    def holds(self, at: datetime) -> bool:
        return bool(self.start and self.start <= at and (self.end is None or at <= self.end))


def _step_of(run: Run, r: dict) -> str:
    """The plan step a park row is about: its endpoint's phase, its gate's
    phase (the row's own step when it holds that gate — a re-planned run can
    hold several gates under one id — else the gate the id names now), its
    phase_id, or its subtask's step."""
    ep = str(r.get("endpoint") or "")
    m = re.search(r"/phases/(\d+)/", ep)
    if m:
        return m.group(1)
    m = re.search(r"/gates/([^/]+)/", ep)
    gid = m.group(1) if m else r.get("gate_id")
    if gid:
        from okuro.orchestrator.gate_identity import holders, phase_of

        own = str(r.get("phase_id") or "")
        hit = next((p for p in holders(run.plan, gid) if str(p.get("id")) == own),
                   None) or phase_of(run.plan, gid)
        if hit is not None:
            return str(hit.get("id"))
    if r.get("phase_id") not in (None, ""):
        return str(r["phase_id"])
    sub = str(r.get("subtask") or r.get("subtask_id") or "")
    return sub.split(".", 1)[0] if sub else ""


def _owner_parks(run: Run) -> list[_Park]:
    """Every stretch of the run spent waiting on the OWNER — a question,
    a decision gate, a blocked step's card — never a wait on a machine job.
    Read from the engine's own rows (awaiting_user / await_user_decision and
    what clears them)."""
    parks: list[_Park] = []
    cur: Optional[_Park] = None
    last_step = ""
    for n, r in run.log:
        t = r.get("type")
        at = _utc(r.get("ts"))
        if t in ("awaiting_user", "await_user_decision"):
            if cur is not None:
                cur.end, cur = at, None
            waits = r.get("waiting_on") or ("machine" if r.get("kind") == "job" else "user")
            if waits == "user":
                cur = _Park(at, n, _step_of(run, r) or last_step)
                parks.append(cur)
        elif t in ("awaiting_user_cleared", "await_user_decision_resolved", "task_cancelled") \
                or (t == "status_changed" and r.get("status") in TERMINAL):
            if cur is not None:
                cur.end, cur = at, None
        step = _step_of(run, r)
        if step:
            last_step = step
    return parks


def _mentions_repo(text: str, repo: Optional[Path]) -> bool:
    if repo is None:
        return False
    home = str(Path.home())
    forms = {str(repo), str(repo).replace(home, "~", 1)}
    return any(f and f in text for f in forms)


def check_integrity(run: Run) -> Check:
    c = _check("h")
    repo = run.src.repo
    c.add(None, f"run window {_z(run.start)} -> {_z(run.end)}", "task.yaml created_at",
          run.end_ref)
    # 1. commits / writes by a task process
    commits = _git_commits(run)
    task_shas: set = set()
    bad = 0
    for an, r in run.activity:
        if r.get("type") != "tool_use":
            continue
        text = str(r.get("preview") or "")
        if r.get("name") in ("Edit", "Write", "MultiEdit", "NotebookEdit") and repo \
                and text.startswith(str(repo) + "/") and "/worktrees/" not in text:
            bad += 1
            c.add(False, f"subtask {r.get('subtask_id')} wrote okuro source {text}", run.A(an))
            continue
        m = _GIT_WRITE.search(text)
        if r.get("name") != "Bash" or not m or not _mentions_repo(text, repo):
            continue
        at = _utc(r.get("ts"))
        hit = [k for k in commits if at and k["at"] and k["subject"]
               and timedelta(seconds=-120) <= k["at"] - at <= timedelta(minutes=15)
               and k["subject"][:60] in text]
        task_shas |= {k["sha"] for k in hit}
        bad += 1
        c.add(False, f"subtask {r.get('subtask_id')} ran git {m.group(1)} in the okuro checkout"
              + (" -> " + ", ".join(f"{k['sha'][:9]} {k['subject'][:70]}" for k in hit) if hit
                 else " (no matching commit in git log)"), run.A(an),
              *(f"git {k['sha'][:9]} {_z(k['at'])}" for k in hit))
    if not bad:
        c.add(True, f"no task process wrote or committed to {repo} "
                    f"({len(commits)} commit(s) in the window, none from a task tool row)",
              "git log --all", ".activity.jsonl")
    # 2. deploys during the run — allowed while the run is parked on the
    # owner AND the deployed commit records his go (owner decision
    # 2026-10-18): then the run changed with his go at that step
    deploys = _deploys(run)
    parks = _owner_parks(run) if deploys else []
    for n, at, sha, what in deploys:
        where = f"auto-deploy.log:{n}"
        if any(s.startswith(sha) for s in task_shas):
            c.add(False, f"deploy {sha} at {_z(at)} during the run — {what} (the task's OWN "
                         f"commit)", where)
            continue
        park = next((p for p in parks if p.holds(at)), None)
        if park is None:
            c.add(False, f"deploy {sha} at {_z(at)} while the run was active (not parked on the "
                         f"owner) — {what}", where)
            continue
        step = f"step {park.step}" if park.step else "a step the log does not name"
        go = _owner_go(run, sha)
        if go is None:
            c.add(False, f"deploy {sha} at {_z(at)} while the run was parked on the owner at "
                         f"{step} — but no owner go is recorded for {sha} (a '{OWNER_GO_TRAILER}:' "
                         f"trailer on the merge, or a refs/notes/{OWNER_GO_NOTES} note)", where,
                  run.L(park.line))
            continue
        picked = next((ln for ln, r in run.log if r.get("type") == "engine_version"
                       and str(r.get("sha") or "")[:7] == sha[:7]), None)
        c.add(True, f"deploy {sha} at {_z(at)} — changed with the owner's go at {step} "
                    f"(parked on the owner since {_z(park.start)}; go: {go[0][:120]})", where,
              run.L(park.line), go[1],
              f"{run.L(picked)} engine_version {sha}" if picked else "")
    if not deploys and run.src.deploy_log and run.src.deploy_log.is_file():
        c.add(True, "no deploy during the run", str(run.src.deploy_log))
    # 3. dead ends
    dead = [(n, r) for n, r in run.rows("subtask_failed_permanently", "subtask_failed_fast")
            if r.get("cause") == "consent" or "consent" in str(r.get("error") or r.get("reason")
                                                                 or "").lower()]
    for n, r in dead:
        c.add(False, f"{r.get('type')} {r.get('subtask')}: "
                     f"{str(r.get('error') or r.get('reason'))[:140]}", run.L(n))
    parks = [(n, r) for n, r in run.rows("awaiting_user")
             if r.get("kind") == "blocked_review" and "/phases/" not in str(r.get("endpoint") or "")]
    for n, r in parks:
        c.add(False, "park without a question: " + str(r.get("message") or "").split("\n")[0],
              run.L(n))
    if not dead and not parks:
        c.add(True, "no consent failed permanently; every blocked park named its step",
              "log.jsonl")
    # 4. blind retries with only owner questions open
    raised: dict[str, list] = {}
    answered = {r.get("question_id"): _utc(r.get("ts")) for _, r in run.rows("owner_question_answered")}
    blind = 0
    for n, r in run.log:
        t = r.get("type")
        if t == "owner_question_raised":
            raised.setdefault(str(r.get("subtask")), []).append((n, r))
        elif t == "subtask_running" and raised.get(str(r.get("subtask"))):
            at = _utc(r.get("ts"))
            open_q = [(qn, q) for qn, q in raised[str(r["subtask"])]
                      if not answered.get(q.get("question_id"))
                      or (at and answered[q["question_id"]] > at)]
            if open_q:
                blind += 1
                c.add(False, f"subtask {r['subtask']} re-ran at {_z(at)} while the owner's "
                             f"question(s) {', '.join(q['question_id'] for _, q in open_q)} were "
                             f"unanswered", run.L(n), *(run.L(qn) for qn, _ in open_q))
            raised[str(r["subtask"])] = []
    if not blind:
        c.add(True, "no step re-ran over an unanswered owner question", "log.jsonl")
    # 5. engine work after a stop
    stop = next(((n, r) for n, r in run.log if r.get("type") == "task_cancelled"
                 or (r.get("type") == "status_changed" and r.get("status") == "stopped")), None)
    if stop:
        after = [(n, r) for n, r in run.log if n > stop[0] and r.get("type") in _ENGINE_ROWS]
        for n, r in after:
            c.add(False, f"{r['type']} after the stop ({r.get('reason') or r.get('new_pid') or ''})",
                  run.L(n), run.L(stop[0]))
        if not after:
            c.add(True, "no engine row after the stop", run.L(stop[0]))
    return c


# --- j. workarounds ------------------------------------------------------------------

#: A platform request that asks okuro for MODEL knowledge (critic c3bd1b84
#: §3.6) — a table / default / rule / converter row / node class, the things
#: a Recipe holds. A generic gap (a missing tool, a bug) is listed, not failed.
_KNOWLEDGE_ASK = re.compile(
    r"\b(?:tables?|rows?|defaults?|rules?|converters?|widgets?|node[ -]class(?:es)?|"
    r"family|families|hard-?cod\w*|formula)\b", re.I)


def _okuro_aliases(tree) -> set[str]:
    import ast

    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name == "okuro" or a.name.startswith("okuro."):
                    names.add((a.asname or a.name).split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module and (
                node.module == "okuro" or node.module.startswith("okuro.")):
            for a in node.names:
                names.add(a.asname or a.name)
    return names


def _root_name(node) -> Optional[str]:
    import ast

    while isinstance(node, (ast.Attribute, ast.Subscript)):
        node = node.value
    return node.id if isinstance(node, ast.Name) else None


def _patches(path: Path) -> list[tuple[int, str]]:
    """(line, text) of every statement in a task script that assigns into an
    imported okuro module or object (``RG.WIDGETS[...] = ...``,
    ``setattr(okuro_mod, ...)``) — the in-process workaround C12 found."""
    import ast

    try:
        src = path.read_text(encoding="utf-8")
        tree = ast.parse(src)
    except (OSError, SyntaxError, ValueError):
        return []
    aliases = _okuro_aliases(tree)
    if not aliases:
        return []
    lines = src.splitlines()
    out: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        targets = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
            targets = [node.target]
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                and node.func.id in ("setattr", "delattr") and node.args:
            if _root_name(node.args[0]) in aliases:
                out.append((node.lineno, lines[node.lineno - 1].strip()))
            continue
        for t in targets:
            if isinstance(t, (ast.Attribute, ast.Subscript)) and _root_name(t) in aliases:
                out.append((node.lineno, lines[node.lineno - 1].strip()))
                break
    return out


def check_workarounds(run: Run) -> Check:
    c = _check("j")
    bad = 0
    for n, r in run.rows("platform_request"):
        text = " ".join(str(r.get(k) or "") for k in ("summary", "needed_for", "workaround"))
        m = _KNOWLEDGE_ASK.search(text)
        if m:
            bad += 1
            c.add(False, f"platform request {r.get('question_id')} (subtask {r.get('subtask')}) "
                         f"asks okuro for model knowledge ({m.group(0)!r}): "
                         f"{str(r.get('summary') or '')[:140]}", run.L(n))
        else:
            c.add(None, f"platform request {r.get('question_id')} (subtask {r.get('subtask')}): "
                        f"{str(r.get('summary') or '')[:140]}", run.L(n))
    for path in sorted(run.dir.rglob("*.py")) if run.dir.is_dir() else []:
        for line, text in _patches(path):
            bad += 1
            c.add(False, f"{path.relative_to(run.dir)} patches okuro in-process: {text[:140]}",
                  f"{path.relative_to(run.dir)}:{line}")
    if not bad:
        c.add(True, "no platform request asks for model knowledge; no task script patches "
                    "okuro", "log.jsonl", str(run.dir))
    return c


# --- k. planned ---------------------------------------------------------------------

def check_planned(run: Run) -> Check:
    c = _check("k")
    wf = str(run.task.get("workflow_id") or "").strip()
    bound = str(run.task.get("onboarding_request_id") or "").strip()
    if wf:
        rev = run.task.get("workflow_rev")
        c.add(False, f"the run is bound to the drawn workflow {wf}"
              + (f" rev {rev}" if rev else "") + " — its steps were drawn, not planned",
              "task.yaml workflow_id")
    elif bound:
        c.add(True, f"planned by the planner, bound to request {bound}",
              "task.yaml onboarding_request_id")
    else:
        c.add(False, "the task names no onboarding request", "task.yaml")
    for n, r in run.rows("replan_applied"):
        c.add(None, f"re-plan rev {r.get('rev')}: {len(r.get('new_phases') or [])} phase(s) "
                    f"added, {len(r.get('superseded') or [])} step(s) superseded", run.L(n))
    return c


# --- the audit ---------------------------------------------------------------------

# --- l. served ---------------------------------------------------------------------

def check_served(run: Run) -> Check:
    """A kind okuro serves itself is proven by its own qualifier: the bundle
    the run's pull made carries an activated stamp. No Recipe is due."""
    c = _check("l")
    for bid, b, where in run.served_bundles():
        q = getattr(b, "qualification", None) or {}
        state = q.get("state") or "not stamped"
        ok = bool(q.get("activated")) and state == "activated"
        measured = ", ".join(f"{k} {q[k]}" for k in ("tok_s", "tools_ok", "serving_ctx", "gpu")
                             if q.get(k) is not None)
        c.add(ok, f"bundle {bid} ({b.capability}, engine {b.engine or '?'}): activation {state}"
              + (f" at {q.get('at')}" if q.get("at") else "")
              + (f" — {measured}" if ok and measured else "")
              + (f" — {q.get('error')}" if q.get("error") else ""), where)
    return c


def _served_note(run: Run, c: Check) -> Check:
    """For a run that only onboarded a kind okuro serves itself, a Recipe
    check has nothing to judge: say so instead of an empty check."""
    if not c.items and run.served_bundles() and not run.recipe_refs():
        ids = ", ".join(bid for bid, _, _ in run.served_bundles())
        c.add(None, f"not required: okuro serves {ids} itself (check l)", "check l")
    return c


# --- m. test subjects ------------------------------------------------------------------

def _model_words(run: Run, asset_id: str) -> str:
    """The words the model got for one result (meta.run.prompt.sent), or ""."""
    if run.store is None:
        return ""
    try:
        got = run_results.query("SELECT id, meta FROM assets WHERE id = ?", (asset_id,),
                                db=run.store)
        meta = json.loads((got[0]["meta"] if got else None) or "{}")
    except (sqlite3.Error, ValueError, TypeError):
        return ""
    return str((((meta or {}).get("run") or {}).get("prompt") or {}).get("sent") or "")


def check_subjects(run: Run) -> Check:
    """Owner rule 2026-10-16 ("no children - rest is allowed"): every test
    batch of the run passed the test-subject check — its items' words, the
    words the model got for each result, and no run refused for a minor."""
    from okuro.ai_models.testset_subjects import RUN_REFUSED, minor_subjects

    c = _check("m")
    for n, step in run.job_steps("test_batch"):
        job = str(step.get("job_id"))
        res, path = run.job_result(job)
        res = res or {}
        tag = f"test_batch {step.get('subtask')} (job {job})"
        items = [it for it in run.job_args(job).get("items") or [] if isinstance(it, dict)]
        rows = list(res.get("results") or []) + list(res.get("failed") or [])
        words = sorted({str(x.get("words") or "") for x in items + rows} - {""})
        sent = [(a, _model_words(run, a)) for x in res.get("results") or []
                for a in x.get("asset_ids") or []]
        sent = [(a, w) for a, w in sent if w]
        bad = [f"input {w[:60]!r} names {', '.join(repr(h) for h in hits)}"
               for w in words for hits in [minor_subjects(w)] if hits]
        bad += [f"the words the model got for {a[:8]} name {', '.join(repr(h) for h in hits)}"
                for a, w in sent for hits in [minor_subjects(w)] if hits]
        bad += [f"a test run was refused for a minor: {str(x.get('error'))[:160]}"
                for x in res.get("failed") or [] if RUN_REFUSED in str(x.get("error") or "")]
        if not words and not sent and not bad:
            c.add(None, f"{tag}: no words recorded", path, run.L(n))
            continue
        c.add(not bad, f"{tag}: {len(words)} input(s), {len(sent)} words the model got — "
              + ("; ".join(bad) if bad else "none names a child or a minor"),
              path, run.L(n), *(["assets.meta run.prompt"] if sent else []))
    return c


CHECKS = (check_research, check_consent, check_download, check_recipe, check_tests,
          check_go_live, check_make, check_integrity, check_setup, check_workarounds,
          check_planned, check_served, check_subjects)


def audit(src: Sources) -> dict:
    run = Run(src)
    try:
        checks = [fn(run).to_dict() for fn in CHECKS]
        request_modes, modes = run.request_modes(), run.research_modes()
    finally:
        for s in (run.store, run.leases):
            if s is not None:
                s.close()
    summary = {k: sum(1 for ch in checks if ch["status"] == k) for k in (PASS, FAIL, NOT_REACHED)}
    # a planned run's description is its whole prompt: its first line names it
    head = str(run.task.get("description") or "").strip().splitlines()
    return {"task_id": src.task_id, "description": head[0] if head else "",
            "status": run.task.get("status"), "workflow": run.task.get("workflow_id"),
            "request_id": run.request_id, "request_modes": request_modes,
            "modes": modes,
            "window": {"start": _z(run.start), "end": _z(run.end), "end_ref": run.end_ref},
            "sources": {"task_dir": str(run.dir), "store": str(src.db_path),
                        "inference_db": str(src.inference_db), "repo": str(src.repo),
                        "deploy_log": str(src.deploy_log)},
            "checks": checks, "summary": summary}


_MARK = {True: "✓", False: "✗", None: "·"}


def render(doc: dict) -> str:
    out = [f"U3 onboarding audit · {doc['task_id']} · {doc.get('description')}",
           f"status {doc.get('status')} · modes {', '.join(doc.get('modes') or []) or '—'} · "
           f"window {doc['window']['start']} -> {doc['window']['end']}",
           "  ".join(f"{k} {v}" for k, v in doc["summary"].items()), ""]
    for ch in doc["checks"]:
        out.append(f"{ch['key']}. {ch['title']:<10} {ch['status']}")
        for it in ch["items"]:
            ev = "; ".join(it["evidence"])
            out.append(f"   {_MARK[it['ok']]} {it['text']}" + (f"  [{ev}]" if ev else ""))
        if not ch["items"]:
            out.append("   · no record of this stage in the run")
    return "\n".join(out)
