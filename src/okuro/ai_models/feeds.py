# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Daily discovery feeds v1 (Discovery v2, package D3). One run
#          context (FeedRun) carries the HTTP seam, the per-source cost/health
#          counters and the state the classifier needs: the ComfyUI templates
#          index for rung 1 and a base-model lookup for rung-3 inheritance.
#          Five feeds: HF per-mode selectors, HF org watchlist, HF model tree
#          (quantized children), ComfyUI workflow templates, Civitai enums diff
#          + Newest/Day. Every adapter fails soft and is counted.
# index:
#   constants (DEFAULT_ORGS, CIVITAI_TYPES, budgets)
#   class SourceStats | class FeedStore | class NullStore
#   def source_get                       (the real transport: source_http)
#   class FeedRun
#     .get_json / .json_getter           (counted, memoised, fail-soft)
#     .prepare                           (templates + Civitai enums, before the categories)
#     .classify_kw | .base_lookup        (rung 1 index, rung 3 inheritance)
#     .search                            (dispatch for the feed-only category sources)
#     .rescue_oversize | .model_tree     (quantized children that fit this machine)
#     .finish                            (snapshots + cost/health line)
#   def comfy_templates_index | def template_models | def augmented_index
#   def civitai_enums_diff | def validate_civitai_filters
#   def quant_size_gb | def gpu_fits
# AGENT_HEADER_END -->
"""Daily model feeds (Discovery v2 D3; plan 6092eaee, research 37c556ab §1).

The five feeds and what each one is for:

======================  =====================================================
Feed (stats source)     Endpoint / purpose
======================  =====================================================
``hf-modes``            ``/api/models?pipeline_tag|filter=<tag>`` for every HF
                        word in the mode registry, sorted createdAt AND
                        trendingScore. The selectors are DERIVED from
                        :mod:`okuro.ai_models.modes` (discovery.mode_categories)
``hf-orgs``             ``/api/models?author=<org>&sort=lastModified`` for a
                        config-driven org watchlist
``hf-tree``             ``/api/models/<id>?expand=childrenModelCount`` then
                        ``filter=base_model:quantized:<id>`` → quants that fit
                        24 / 48 GB (data only; the T5 trigger is D5's)
``comfy-templates``     ``Comfy-Org/workflow_templates`` index.json (ETag
                        cached) + per-template JSON ``properties.models[]``;
                        the index feeds classifier rung 1
``civitai``             ``/api/v1/enums`` → ActiveBaseModel diff (T1 data) and
                        ``/api/v1/models?sort=Newest&period=Day`` per relevant
                        type, filters validated against the enums, cursor paged
======================  =====================================================

Fail-soft rule: a dead source costs its own rows and nothing else. Every
request is counted in a :class:`SourceStats` line (requests, errors, ms,
items) that is logged and stored per run (``model_feed_runs``).

Credentials: HF calls carry ``credentials.auth_header("hf")``. Civitai goes
out anonymously (enums and Newest work without a token, MEASURED 2026-10-01)
and retries ONCE with ``auth_header("civitai")`` on 401/403 — never a keyring
name guessed here.
"""

from __future__ import annotations

import json
import logging
import re
import time
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

from .source_http import user_agent

log = logging.getLogger("okuro.ai_models.feeds")

HF_API = "https://huggingface.co/api/models"
CIVITAI_API = "https://civitai.com/api/v1"
COMFY_INDEX_URL = ("https://raw.githubusercontent.com/Comfy-Org/workflow_templates/"
                   "main/templates/index.json")
COMFY_TEMPLATE_URL = ("https://raw.githubusercontent.com/Comfy-Org/workflow_templates/"
                      "main/templates/{name}.json")
COMFY_COMMIT_URL = "https://api.github.com/repos/Comfy-Org/workflow_templates/commits/main"

ORGS_CONVENTION_KEY = "ai_models.discovery_orgs"

#: The org watchlist when the host declares none. Publishers whose new repo
#: is itself the news (a Comfy-Org repackage = native ComfyUI support).
DEFAULT_ORGS: tuple[str, ...] = (
    "Comfy-Org", "Lightricks", "Wan-AI", "Qwen", "tencent", "black-forest-labs",
    "stabilityai", "openbmb", "ByteDance", "MiniMaxAI", "Tongyi-MAI",
)

#: Civitai model types worth a daily Newest pass: whole models, not adapters.
#: LoRAs are hundreds a day and adapters, not models.
CIVITAI_TYPES: tuple[str, ...] = ("Checkpoint", "Upscaler", "MotionModule")

#: The proven-model shelf (owner, 2026-10-15: "Text creation (LLM, coding …)
#: I don't see relevant models"). Every other feed sees only what is NEW or
#: trending, so a strong model a major lab released two months ago never
#: entered the catalog — MEASURED 2026-10-15: 3 of 63 text and vision rows came
#: from a major lab, all older or installed. The shelf reads each lab's MOST
#: DOWNLOADED models of the kinds okuro serves itself (text, code, vision),
#: released within SHELF_MAX_AGE_DAYS, plus the most downloaded code models.
SHELF_CONVENTION_KEY = "ai_models.shelf_orgs"
SHELF_ORGS: tuple[str, ...] = (
    "Qwen", "google", "meta-llama", "mistralai", "openai", "deepseek-ai", "zai-org",
    "microsoft", "nvidia", "ibm-granite", "moonshotai", "MiniMaxAI", "allenai",
    "HuggingFaceTB", "LiquidAI", "openbmb", "tencent", "baidu", "XiaomiMiMo",
    "ByteDance-Seed",
)
SHELF_PIPELINES: tuple[str, ...] = ("text-generation", "image-text-to-text")
SHELF_QUERIES: tuple[str, ...] = ("coder", "devstral", "codestral")
SHELF_PER_ORG = 6              # most-downloaded repos read per org and kind
SHELF_PER_QUERY = 30           # most-downloaded repos read per code query
#: Older than this is the past, not the shelf. 18 months, MEASURED 2026-10-15:
#: the most downloaded code model (Qwen3-Coder-30B-A3B, 3.4 M a month as GGUF)
#: is 14 months old; the generation before it (Qwen2.5-Coder) is 23.
SHELF_MAX_AGE_DAYS = 548
SHELF_RESCUE_BUDGET = 30       # its own tree reads: lab originals are often bf16

ORG_LIMIT = 10                 # newest-modified repos read per org
ORG_MAX_AGE_DAYS = 30          # an org repo older than this is not news
TEMPLATE_FETCH_BUDGET = 60     # per-template JSONs fetched per run (newest first)
TEMPLATE_NEW_DAYS = 14         # a template dated within this is a candidate source
TEMPLATE_REPO_BUDGET = 12      # HF repos resolved from new templates per run
TREE_BUDGET = 30               # published candidates whose model tree is read per run
RESCUE_BUDGET = 20             # oversize candidates whose tree is read to re-admit them
BASE_LOOKUP_BUDGET = 25        # base repos fetched for rung-3 inheritance per run
FRESH_HOURS = 72              # a release younger than this is "fresh"
FRESH_SLOTS = 2               # per mode: reserved for fresh releases of trusted publishers
CIVITAI_PAGE_LIMIT = 100
CIVITAI_MAX_PAGES = 2

#: Fields requested from the HF list / detail endpoints. `expand` REPLACES
#: `full=true` (measured 2026-09-15). `childrenModelCount` is NOT accepted on
#: the LIST endpoint (HTTP 400 "Invalid option", measured 2026-10-01) and is
#: read from the detail endpoint by the model-tree feed instead.
HF_EXPAND = (
    "safetensors", "gguf", "cardData", "tags", "library_name", "sha",
    "lastModified", "downloads", "likes", "trendingScore", "createdAt", "gated",
    "pipeline_tag", "author",
    # D2e: config.architectures — the class that runs a model without a
    # diffusers pipeline (ForCausalLM = a language model; Musicgen = music).
    "config",
)

_PURPOSE = "model-discovery"
#: the one agent (source_http.user_agent) — kept as a name for the feed's
#: own header dict; the client sets it on every request either way
USER_AGENT = user_agent(_PURPOSE)


# --- cost / health -------------------------------------------------------------

@dataclass
class SourceStats:
    requests: int = 0
    errors: int = 0
    ms: int = 0
    items: int = 0
    notes: list[str] = field(default_factory=list)

    def line(self, name: str) -> str:
        return (f"{name}: {self.requests} req, {self.errors} err, {self.ms} ms, "
                f"{self.items} items")


# --- persistence seam -------------------------------------------------------------

class NullStore:
    """No database. Used by offline runs (an injected search function) and by
    tests that do not want one; every read is empty, every write a no-op."""

    def known_ids(self) -> set[str]:
        return set()

    def get_state(self, key: str) -> Optional[dict]:
        return None

    def set_state(self, key: str, value: Any, etag: Optional[str] = None) -> None:
        return None

    def family_seen(self, source: str, family: str) -> None:
        return None

    def stored_modes(self, catalog_id: str) -> Optional[list[str]]:
        return None

    def template_models(self) -> dict[str, list[dict]]:
        return {}

    def save_template_models(self, template: str, models: list[dict],
                             date: Optional[str], commit: Optional[str]) -> None:
        return None

    def save_quant_children(self, base: str, rows: list[dict]) -> None:
        return None

    def snapshot(self, rows: list[dict]) -> None:
        return None

    def record_runs(self, stats: dict[str, SourceStats]) -> None:
        return None


class FeedStore(NullStore):
    """okuro.db-backed state (migration 174). Every method fails soft: a
    store hiccup must not end a discovery run."""

    def _db(self):
        from okuro.db import get_db

        return get_db()

    def known_ids(self) -> set[str]:
        try:
            return {r["catalog_id"] for r in
                    self._db().fetchall("SELECT catalog_id FROM model_discoveries")}
        except Exception:
            return set()

    def get_state(self, key: str) -> Optional[dict]:
        try:
            r = self._db().fetchone(
                "SELECT value, etag, updated_at FROM model_feed_state WHERE key = ?",
                (key,))
            return dict(r) if r else None
        except Exception:
            return None

    def set_state(self, key: str, value: Any, etag: Optional[str] = None) -> None:
        try:
            self._db().execute(
                """INSERT INTO model_feed_state (key, value, etag, updated_at)
                   VALUES (?, ?, ?, datetime('now'))
                   ON CONFLICT(key) DO UPDATE SET value = excluded.value,
                       etag = excluded.etag, updated_at = datetime('now')""",
                (key, value if isinstance(value, str) else json.dumps(value), etag))
        except Exception as exc:
            log.warning("feed state %s not saved: %s", key, exc)

    def family_seen(self, source: str, family: str) -> None:
        try:
            self._db().execute(
                "INSERT OR IGNORE INTO model_family_events (source, family) VALUES (?, ?)",
                (source, family))
        except Exception:
            pass

    def stored_modes(self, catalog_id: str) -> Optional[list[str]]:
        try:
            r = self._db().fetchone(
                "SELECT modes FROM model_discoveries WHERE catalog_id = ?", (catalog_id,))
            return json.loads(r["modes"]) if r and r["modes"] else None
        except Exception:
            return None

    def template_models(self) -> dict[str, list[dict]]:
        out: dict[str, list[dict]] = {}
        try:
            rows = self._db().fetchall(
                "SELECT template, model_file, url, directory, repo_id "
                "FROM comfy_template_models")
        except Exception:
            return out
        for r in rows:
            out.setdefault(r["template"], []).append(dict(r))
        return out

    def save_template_models(self, template, models, date, commit) -> None:
        try:
            db = self._db()
            if not models:
                # A template with no downloadable model still counts as read;
                # one sentinel row keeps it from being re-fetched every run.
                models = [{"name": "", "url": None, "directory": None, "repo_id": None}]
            for m in models:
                db.execute(
                    """INSERT INTO comfy_template_models (template, model_file, url,
                           directory, repo_id, template_date, commit_sha, fetched_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, datetime('now'))
                       ON CONFLICT(template, model_file) DO UPDATE SET
                           url = excluded.url, directory = excluded.directory,
                           repo_id = excluded.repo_id,
                           template_date = excluded.template_date,
                           commit_sha = excluded.commit_sha,
                           fetched_at = datetime('now')""",
                    (template, m.get("name") or "", m.get("url"), m.get("directory"),
                     m.get("repo_id"), date, commit))
        except Exception as exc:
            log.warning("template models for %s not saved: %s", template, exc)

    def save_quant_children(self, base: str, rows: list[dict]) -> None:
        try:
            db = self._db()
            for r in rows:
                db.execute(
                    """INSERT INTO model_quant_children (base_catalog_id, child_repo,
                           quant, size_gb, size_basis, fits, fits_24, fits_48,
                           downloads, seen_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
                       ON CONFLICT(base_catalog_id, child_repo) DO UPDATE SET
                           quant = excluded.quant, size_gb = excluded.size_gb,
                           size_basis = excluded.size_basis, fits = excluded.fits,
                           fits_24 = excluded.fits_24, fits_48 = excluded.fits_48,
                           downloads = excluded.downloads, seen_at = datetime('now')""",
                    (base, r["child_repo"], r.get("quant"), r.get("size_gb"),
                     r.get("size_basis"), json.dumps(r.get("fits") or []),
                     _tri(r.get("fits_24")), _tri(r.get("fits_48")),
                     r.get("downloads")))
        except Exception as exc:
            log.warning("quant children of %s not saved: %s", base, exc)

    def snapshot(self, rows: list[dict]) -> None:
        try:
            db = self._db()
            for r in rows:
                db.execute(
                    """INSERT INTO model_feed_snapshots (catalog_id, day,
                           trending_score, likes, downloads, children)
                       VALUES (?, ?, ?, ?, ?, ?)
                       ON CONFLICT(catalog_id, day) DO UPDATE SET
                           trending_score = excluded.trending_score,
                           likes = excluded.likes, downloads = excluded.downloads,
                           children = COALESCE(excluded.children,
                                               model_feed_snapshots.children)""",
                    (r["catalog_id"], r["day"], r.get("trending_score"),
                     r.get("likes"), r.get("downloads"),
                     json.dumps(r["children"]) if r.get("children") else None))
        except Exception as exc:
            log.warning("feed snapshot not saved: %s", exc)

    def record_runs(self, stats: dict[str, SourceStats]) -> None:
        try:
            db = self._db()
            for name, s in stats.items():
                db.execute(
                    "INSERT INTO model_feed_runs (source, requests, errors, ms, items, note)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (name, s.requests, s.errors, s.ms, s.items,
                     "; ".join(s.notes)[:500] or None))
        except Exception as exc:
            log.warning("feed run line not saved: %s", exc)


def _tri(v) -> Optional[int]:
    return None if v is None else (1 if v else 0)


def snapshot_delta(catalog_id: str, *, db=None) -> Optional[dict]:
    """Today's trending/likes/downloads minus the latest earlier snapshot.

    None when there are not two days to compare. The delta, not the absolute
    number, is the adoption signal (HF downloads are gameable).
    """
    try:
        if db is None:
            from okuro.db import get_db

            db = get_db()
        rows = db.fetchall(
            "SELECT day, trending_score, likes, downloads FROM model_feed_snapshots "
            "WHERE catalog_id = ? ORDER BY day DESC LIMIT 2", (catalog_id,))
    except Exception:
        return None
    if len(rows) < 2:
        return None
    a, b = dict(rows[0]), dict(rows[1])
    return {"day": a["day"], "since": b["day"],
            **{k: (a[k] or 0) - (b[k] or 0)
               for k in ("trending_score", "likes", "downloads")}}


# --- transport -----------------------------------------------------------------

def source_get(url: str, headers: dict, timeout: int) -> tuple[int, bytes, dict]:
    """GET → (status, body, headers) through THE one client (``source_http``:
    its User-Agent, a token kept on its own host across redirects). HTTP
    errors are a status, not a raise; a network failure raises (the caller
    counts it as an error)."""
    from .source_http import client

    return client(_PURPOSE, timeout=timeout).fetch(url, headers=headers)


def _url(base: str, params: Optional[dict]) -> str:
    return f"{base}?{urllib.parse.urlencode(params, doseq=True)}" if params else base


# --- the run context -------------------------------------------------------------

class FeedRun:
    """State for one daily run. Construct, ``prepare()``, scan categories
    with it, then ``finish()``.

    ``http(url, headers, timeout) -> (status, body, headers)`` is the one
    network seam; tests replay recorded fixtures through it.
    """

    def __init__(self, *, http: Optional[Callable] = None,
                 store: Optional[NullStore] = None, detection: Optional[dict] = None,
                 credentials: Optional[Callable[[str], dict]] = None,
                 offline: bool = False, today: Optional[str] = None,
                 orgs: Optional[list[str]] = None, now: Optional[datetime] = None):
        self.http = http or source_get
        self.store = store if store is not None else FeedStore()
        self.detection = detection or {"gpus": []}
        self._auth = credentials
        self.offline = offline
        self.today = today or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        self._orgs = orgs
        self.now = now or datetime.now(timezone.utc)
        self.stats: dict[str, SourceStats] = {}
        self._memo: dict[str, Any] = {}
        self.known: set[str] = set() if offline else self.store.known_ids()
        self.templates_index: Any = None
        self.template_repos: dict[str, list[str]] = {}   # repo_id -> template names
        self.civitai_enums: Optional[dict] = None
        self.new_families: list[str] = []
        self.hf_records: dict[str, dict] = {}            # catalog_id -> raw HF record
        self.children: dict[str, dict] = {}              # catalog_id -> childrenModelCount
        self.quants: dict[str, list[dict]] = {}          # catalog_id -> fitting quants
        self._base_cache: dict[str, Optional[list[str]]] = {}
        self._base_fetches = 0
        self._tree_reads = {"data": 0, "rescue": 0}

    # -- http ---------------------------------------------------------------------

    def stat(self, source: str) -> SourceStats:
        return self.stats.setdefault(source, SourceStats())

    def auth(self, source: str) -> dict:
        if self._auth is not None:
            try:
                return dict(self._auth(source) or {})
            except Exception:
                return {}
        try:
            from .credentials import auth_header

            return auth_header(source)
        except Exception:
            return {}

    def fetch(self, source: str, url: str, params: Optional[dict] = None, *,
              headers: Optional[dict] = None, timeout: int = 20,
              memo: bool = True) -> tuple[Optional[int], bytes, dict]:
        """Counted GET. Never raises. Status None = network failure."""
        full = _url(url, params)
        key = full + "|" + json.dumps(sorted((headers or {}).items()))
        if memo and key in self._memo:
            return self._memo[key]
        st = self.stat(source)
        if self.offline:
            return None, b"", {}
        hdrs = {"User-Agent": USER_AGENT, **(headers or {})}
        t0 = time.monotonic()
        st.requests += 1
        try:
            status, body, rh = self.http(full, hdrs, timeout)
        except Exception as exc:
            st.errors += 1
            st.notes.append(f"{type(exc).__name__}: {str(exc)[:80]}")
            out = (None, b"", {})
        else:
            if status is None or status >= 400:
                st.errors += 1
                st.notes.append(f"HTTP {status} {full[:100]}")
            out = (status, body, rh)
        st.ms += int((time.monotonic() - t0) * 1000)
        if memo and out[0] == 200:
            self._memo[key] = out
        return out

    def get_json(self, source: str, url: str, params: Optional[dict] = None, *,
                 headers: Optional[dict] = None, timeout: int = 20) -> Any:
        status, body, _ = self.fetch(source, url, params, headers=headers,
                                     timeout=timeout)
        if status != 200:
            return None
        try:
            return json.loads(body)
        except (ValueError, TypeError):
            self.stat(source).errors += 1
            self.stat(source).notes.append(f"bad JSON {url[:80]}")
            return None

    def json_getter(self, source: str) -> Callable:
        """A ``discovery._get_json``-shaped callable bound to one stats source.
        HF list records it returns are kept for the daily snapshot."""
        def _get(url, params=None, headers=None, timeout=15):
            data = self.get_json(source, url, params, headers=headers, timeout=timeout)
            if isinstance(data, list):
                self.stat(source).items += len(data)
                for m in data:
                    if isinstance(m, dict) and (m.get("id") or m.get("modelId")):
                        self.hf_records[f"huggingface:{m.get('id') or m.get('modelId')}"] = m
            return data
        return _get

    # -- classifier inputs ----------------------------------------------------------

    def classify_kw(self) -> dict:
        return {"templates_index": self.templates_index,
                "base_lookup": self.base_lookup}

    def base_lookup(self, base_repo: str) -> Optional[list[str]]:
        """Modes of a base repo, for rung-3 inheritance. Order: a record seen
        this run → a stored discovery → one HF detail read (budgeted). The
        base itself is classified WITHOUT a base lookup — no recursion."""
        base_repo = (base_repo or "").strip()
        if not base_repo or "/" not in base_repo:
            return None
        if base_repo in self._base_cache:
            return self._base_cache[base_repo]
        from . import mode_classifier

        cid = f"huggingface:{base_repo}"
        modes: Optional[list[str]] = None
        rec = self.hf_records.get(cid)
        if rec is None:
            modes = self.store.stored_modes(cid)
        if rec is None and modes is None and not self.offline \
                and self._base_fetches < BASE_LOOKUP_BUDGET:
            self._base_fetches += 1
            rec = self.get_json("hf-base", f"{HF_API}/{base_repo}",
                                {"expand": list(HF_EXPAND)}, headers=self.auth("hf"))
            if isinstance(rec, dict):
                self.hf_records.setdefault(cid, rec)
        if isinstance(rec, dict) and modes is None:
            modes = mode_classifier.classify(
                mode_classifier.evidence_from_hf(rec),
                templates_index=self.templates_index).modes
        self._base_cache[base_repo] = modes
        return modes

    # -- prepare ----------------------------------------------------------------------

    def prepare(self) -> None:
        """Feeds whose output the category scans read: the templates index
        (rung 1 for every candidate) and the Civitai enums (filter validation
        + family diff). Each fails soft on its own."""
        if self.offline:
            return
        try:
            self._prepare_templates()
        except Exception as exc:
            self.stat("comfy-templates").notes.append(f"prepare failed: {exc}"[:200])
        try:
            self._prepare_civitai()
        except Exception as exc:
            self.stat("civitai").notes.append(f"prepare failed: {exc}"[:200])

    def _prepare_templates(self) -> None:
        index, commit = comfy_templates_index(self)
        if index is None:
            return
        stored = self.store.template_models()
        fetched = 0
        for t in sorted(_local_templates(index), key=lambda t: t.get("date") or "",
                        reverse=True):
            name = t.get("name")
            if not name or name in stored:
                continue
            if fetched >= TEMPLATE_FETCH_BUDGET:
                self.stat("comfy-templates").notes.append(
                    "template budget spent; rest next run")
                break
            fetched += 1
            models = template_models(self, name)
            if models is None:
                continue
            self.store.save_template_models(name, models, t.get("date"), commit)
            stored[name] = models
        self.template_repos = {}
        for tname, models in stored.items():
            for m in models:
                rid = m.get("repo_id")
                if rid:
                    self.template_repos.setdefault(rid, [])
                    if tname not in self.template_repos[rid]:
                        self.template_repos[rid].append(tname)
        self.templates_index = augmented_index(index, stored)
        self.stat("comfy-templates").items = sum(1 for _ in _local_templates(index))

    def _prepare_civitai(self) -> None:
        enums = self.get_json("civitai", f"{CIVITAI_API}/enums")
        if not isinstance(enums, dict):
            return
        self.civitai_enums = enums
        self.new_families = civitai_enums_diff(self.store, enums)

    # -- category search for the feed-only sources ------------------------------------

    def search(self, cat: dict, *, limit: int = 20) -> list:
        src = cat.get("source")
        if src == "hf-org":
            return self._search_orgs(cat)
        if src == "comfy-templates":
            return self._search_template_repos(cat)
        if src == "civitai-newest":
            return self._search_civitai_newest(cat)
        if src == "hf-shelf":
            return self._search_shelf(cat)
        return []

    def shelf_orgs(self, cat: Optional[dict] = None) -> list[str]:
        if cat and cat.get("orgs"):
            return list(cat["orgs"])
        try:
            from okuro.yu.conventions import get_convention

            raw = get_convention(SHELF_CONVENTION_KEY, None)
        except Exception:
            raw = None
        if isinstance(raw, list) and all(isinstance(o, str) and o for o in raw):
            return list(raw)
        return list(SHELF_ORGS)

    def orgs(self, cat: Optional[dict] = None) -> list[str]:
        if cat and cat.get("orgs"):
            return list(cat["orgs"])
        if self._orgs is not None:
            return list(self._orgs)
        try:
            from okuro.yu.conventions import get_convention

            raw = get_convention(ORGS_CONVENTION_KEY, None)
        except Exception:
            raw = None
        if isinstance(raw, list) and all(isinstance(o, str) and o for o in raw):
            return list(raw)
        return list(DEFAULT_ORGS)

    # -- fresh releases of trusted publishers ------------------------------------

    def trusted_orgs(self) -> set[str]:
        """The reputable-org list plus the org watchlist, lower-cased."""
        from .catalog import _REPUTABLE_ORGS

        return set(_REPUTABLE_ORGS) | {o.lower() for o in self.orgs()}

    def is_fresh_trusted(self, entry) -> bool:
        """Created < FRESH_HOURS ago by a trusted publisher. A day-1 release
        has no downloads, so the reputation floor cannot judge it — MEASURED
        2026-10-01: 224 releases < 24 h fetched, 0 passed the floor."""
        from .catalog import _entry_org

        ts = (getattr(entry, "quality_signals", None) or {}).get("created_at")
        if not ts or _entry_org(entry) not in self.trusted_orgs():
            return False
        try:
            dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return False
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return timedelta(0) <= self.now - dt <= timedelta(hours=FRESH_HOURS)

    def _search_orgs(self, cat: dict) -> list:
        from .catalog import from_hf_model

        cutoff = (self.now
                  - timedelta(days=int(cat.get("max_age_days") or ORG_MAX_AGE_DAYS)))
        get = self.json_getter("hf-orgs")
        out = []
        for org in self.orgs(cat):
            data = get(HF_API, {"author": org, "sort": "lastModified", "direction": -1,
                                "limit": int(cat.get("limit") or ORG_LIMIT),
                                "expand": list(HF_EXPAND)},
                       headers=self.auth("hf"))
            for m in data if isinstance(data, list) else []:
                if not isinstance(m, dict):
                    continue
                if _older_than(m.get("lastModified"), cutoff):
                    continue
                out.append(from_hf_model(m, **self.classify_kw()))
        self.stat("hf-orgs").items += len(out)
        return out

    def _search_shelf(self, cat: dict) -> list:
        """Each lab's most downloaded text / vision models, and the most
        downloaded code models, released within the shelf's age limit."""
        from .catalog import from_hf_model

        cutoff = (self.now
                  - timedelta(days=int(cat.get("max_age_days") or SHELF_MAX_AGE_DAYS)))
        get = self.json_getter("hf-shelf")
        seen: set[str] = set()
        out = []

        def take(data) -> None:
            for m in data if isinstance(data, list) else []:
                rid = m.get("id") if isinstance(m, dict) else None
                if not rid or rid in seen or _older_than(m.get("createdAt"), cutoff):
                    continue
                seen.add(rid)
                out.append(from_hf_model(m, **self.classify_kw()))

        base = {"sort": "downloads", "direction": -1, "expand": list(HF_EXPAND)}
        for org in self.shelf_orgs(cat):
            for pipe in cat.get("pipelines") or SHELF_PIPELINES:
                take(get(HF_API, {**base, "author": org, "pipeline_tag": pipe,
                                  "limit": int(cat.get("per_org") or SHELF_PER_ORG)},
                         headers=self.auth("hf")))
        for q in cat.get("queries") or SHELF_QUERIES:
            take(get(HF_API, {**base, "search": q, "pipeline_tag": "text-generation",
                              "limit": int(cat.get("per_query") or SHELF_PER_QUERY)},
                     headers=self.auth("hf")))
        return out

    def _search_template_repos(self, cat: dict) -> list:
        """HF repos a RECENT, open-source template installs from. A new
        official workflow is the strongest local-readiness signal there is."""
        from .catalog import from_hf_model

        if not self.templates_index:
            return []
        cutoff = (self.now
                  - timedelta(days=int(cat.get("max_age_days") or TEMPLATE_NEW_DAYS))
                  ).strftime("%Y-%m-%d")
        recent = {t["name"] for t in _local_templates(self.templates_index)
                  if (t.get("date") or "") >= cutoff}
        repos: list[str] = []
        for rid, tnames in self.template_repos.items():
            if recent & set(tnames) and rid not in repos:
                repos.append(rid)
        out = []
        for rid in repos[:int(cat.get("budget") or TEMPLATE_REPO_BUDGET)]:
            rec = self.hf_records.get(f"huggingface:{rid}") or self.get_json(
                "comfy-templates", f"{HF_API}/{rid}", {"expand": list(HF_EXPAND)},
                headers=self.auth("hf"))
            if isinstance(rec, dict):
                self.hf_records.setdefault(f"huggingface:{rid}", rec)
                out.append(from_hf_model(rec, **self.classify_kw()))
        return out

    def _search_civitai_newest(self, cat: dict) -> list:
        from .catalog import from_civitai_model

        types = validate_civitai_filters(self, "types",
                                         list(cat.get("types") or CIVITAI_TYPES))
        out = []
        for t in types:
            params = {"types": t, "sort": "Newest", "period": "Day",
                      "limit": CIVITAI_PAGE_LIMIT, "nsfw": "false"}
            for item in civitai_pages(self, params,
                                      max_pages=int(cat.get("pages") or CIVITAI_MAX_PAGES)):
                out.append(from_civitai_model(item, templates_index=self.templates_index))
        return out

    # -- model tree -------------------------------------------------------------------

    def model_tree(self, entry, *, purpose: str = "data") -> list[dict]:
        """Quantized children of one HF candidate, each with the GPUs of this
        machine it fits on idle. [] when not HF or the budget is spent.

        Two budgets, because they answer different questions: ``rescue``
        reads decide whether an oversize candidate is published at all;
        ``data`` reads only enrich rows already published. Sharing one budget
        was MEASURED to starve the gate — in the first live smoke the image
        modes spent all 30 reads before i2v, and MiniMax-H3 was dropped.
        """
        cid = getattr(entry, "catalog_id", "") or ""
        if not cid.startswith("huggingface:") or self.offline:
            return []
        if cid in self.quants:
            return self.quants[cid]
        cap = {"rescue": RESCUE_BUDGET, "shelf": SHELF_RESCUE_BUDGET}.get(purpose, TREE_BUDGET)
        if self._tree_reads.get(purpose, 0) >= cap:
            return []
        self._tree_reads[purpose] = self._tree_reads.get(purpose, 0) + 1
        repo = cid.split(":", 1)[1]
        auth = self.auth("hf")
        detail = self.get_json("hf-tree", f"{HF_API}/{repo}",
                               {"expand": ["childrenModelCount"]}, headers=auth)
        counts = (detail or {}).get("childrenModelCount") if isinstance(detail, dict) else None
        if isinstance(counts, dict):
            self.children[cid] = counts
        rows: list[dict] = []
        if not isinstance(counts, dict) or (counts.get("quantized") or 0) > 0:
            data = self.get_json("hf-tree", HF_API, {
                "filter": f"base_model:quantized:{repo}", "sort": "downloads",
                "direction": -1, "limit": 20,
                "expand": ["safetensors", "gguf", "downloads", "tags"]}, headers=auth)
            base_params = _params(self.hf_records.get(cid) or {})
            for m in data if isinstance(data, list) else []:
                if not isinstance(m, dict) or not m.get("id"):
                    continue
                size, basis = quant_size_gb(m)
                child_params = _params(m)
                if base_params and child_params and child_params < 0.5 * base_params:
                    # Not a quant of the WHOLE model: a component or a tiny
                    # side file tagged quantized:<base> (measured: a 0.15 B
                    # "pig" GGUF under MiniMax-H3). Its size proves nothing.
                    size, basis = None, (f"partial ({child_params / base_params:.0%}"
                                         " of base params)")
                fits = gpu_fits(size, self.detection)
                rows.append({"child_repo": m["id"], "quant": _quant_of(m["id"]),
                             "size_gb": size, "size_basis": basis, "fits": fits,
                             "fits_24": None if size is None else size <= 24 * 0.9,
                             "fits_48": None if size is None else size <= 48 * 0.9,
                             "downloads": m.get("downloads")})
        self.stat("hf-tree").items += len(rows)
        self.store.save_quant_children(cid, rows)
        self.quants[cid] = rows
        return rows

    def rescue_oversize(self, entry, *, purpose: str = "rescue") -> Optional[dict]:
        """A candidate too big for every GPU here still counts when a quant of
        it fits one (MiniMax-H3: 33 B params, bf16 does not fit 48 GB; its
        GGUF / int8 children do). Returns the smallest fitting quant, or None.
        ``purpose`` "shelf" spends the shelf's own reads, so the categories
        before it cannot starve it."""
        fitting = [r for r in self.model_tree(entry, purpose=purpose)
                   if r.get("fits")]
        if not fitting:
            return None
        return min(fitting, key=lambda r: r["size_gb"] or 1e9)

    # -- finish -----------------------------------------------------------------------

    def finish(self) -> list[str]:
        """Daily snapshot + the cost/health line per source. Returns the lines."""
        rows = []
        for cid, m in self.hf_records.items():
            rows.append({"catalog_id": cid, "day": self.today,
                         "trending_score": m.get("trendingScore"),
                         "likes": m.get("likes"), "downloads": m.get("downloads"),
                         "children": self.children.get(cid)})
        if rows and not self.offline:
            self.store.snapshot(rows)
        if self.new_families:
            self.stat("civitai").notes.append(
                "new families: " + ", ".join(self.new_families)[:300])
        if not self.offline:
            self.store.record_runs(self.stats)
        lines = [s.line(n) for n, s in self.stats.items()]
        for ln in lines:
            log.info("feed cost/health — %s", ln)
        return lines

    def cost_line(self) -> str:
        tot = SourceStats()
        for s in self.stats.values():
            tot.requests += s.requests
            tot.errors += s.errors
            tot.ms += s.ms
        # No square brackets: the CLI prints this through rich, which reads
        # "[…]" as markup and silently drops it (measured in the D3 smoke run).
        per = " · ".join(f"{n} {s.requests}/{s.errors}e/{s.ms}ms"
                         for n, s in self.stats.items())
        return (f"cost: {tot.requests} req, {tot.errors} err, {tot.ms} ms"
                + (f" ({per})" if per else ""))


# --- ComfyUI templates -------------------------------------------------------------

def _local_templates(index: Any):
    from .mode_classifier import _iter_templates, _template_local

    return (t for t in _iter_templates(index) if _template_local(t))


def comfy_templates_index(run: FeedRun) -> tuple[Any, Optional[str]]:
    """The templates index, cached by ETag and commit. 304 → the stored body.
    A failed fetch → the stored body too (stale beats nothing). Returns
    (index or None, commit sha or None)."""
    st = run.stat("comfy-templates")
    cached = run.store.get_state("comfy.index")
    commit_data = run.get_json("comfy-templates", COMFY_COMMIT_URL)
    commit = commit_data.get("sha") if isinstance(commit_data, dict) else None
    prev_commit = (run.store.get_state("comfy.commit") or {}).get("value")
    if cached and commit and commit == prev_commit and cached.get("value"):
        st.notes.append(f"index unchanged at {commit[:9]}")
        return _loads(cached["value"]), commit
    headers = {}
    if cached and cached.get("etag"):
        headers["If-None-Match"] = cached["etag"]
    status, body, rh = run.fetch("comfy-templates", COMFY_INDEX_URL, headers=headers)
    if status == 304 and cached:
        st.notes.append("index 304 (etag)")
        index = _loads(cached["value"])
    elif status == 200:
        index = _loads(body)
        if index is not None:
            run.store.set_state("comfy.index", body.decode("utf-8", "replace"),
                                etag=rh.get("etag"))
    else:
        index = _loads(cached["value"]) if cached and cached.get("value") else None
        if index is not None:
            st.notes.append("index fetch failed; using cached copy")
    if commit:
        run.store.set_state("comfy.commit", commit)
    return index, commit


def _loads(raw) -> Any:
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return None


_HF_FILE_URL = re.compile(r"^https?://huggingface\.co/([^/]+/[^/]+)/(?:resolve|blob)/")


def template_models(run: FeedRun, name: str) -> Optional[list[dict]]:
    """``properties.models[]`` of every node (incl. subgraphs) of one template
    JSON → [{name, url, directory, repo_id}]. None = the fetch failed."""
    data = run.get_json("comfy-templates", COMFY_TEMPLATE_URL.format(
        name=urllib.parse.quote(name)))
    if not isinstance(data, dict):
        return None
    return extract_template_models(data)


def extract_template_models(data: dict) -> list[dict]:
    nodes = list(data.get("nodes") or [])
    for sg in ((data.get("definitions") or {}).get("subgraphs") or []):
        if isinstance(sg, dict):
            nodes.extend(sg.get("nodes") or [])
    out: list[dict] = []
    seen: set[str] = set()
    for n in nodes:
        if not isinstance(n, dict):
            continue
        for m in ((n.get("properties") or {}).get("models") or []):
            if not isinstance(m, dict) or not m.get("name") or m["name"] in seen:
                continue
            seen.add(m["name"])
            hit = _HF_FILE_URL.match(str(m.get("url") or ""))
            out.append({"name": m["name"], "url": m.get("url"),
                        "directory": m.get("directory"),
                        "repo_id": hit.group(1) if hit else None})
    return out


def augmented_index(index: Any, stored: dict[str, list[dict]]) -> list[dict]:
    """The templates index with each template's ``models`` extended by the HF
    repo names its files download from. Rung 1 matches on normalised name, so
    ``Comfy-Org/z_image_turbo`` now meets the template that installs from it.
    The source index is not mutated.

    D2d: each template with stored files also gets ``model_roles`` —
    ``{normalised repo: primary | helper}`` from the ComfyUI directory each
    file loads from (:func:`mode_classifier.template_model_roles`), so rung 1
    credits the template's tags to its generator only, never to the VAE,
    text encoder or background remover beside it."""
    from .mode_classifier import template_model_roles

    out: list[dict] = []
    for t in (t for t in _iter_all(index)):
        t2 = dict(t)
        files = stored.get(t.get("name"), [])
        extra = [m["repo_id"].split("/", 1)[1] for m in files if m.get("repo_id")]
        if extra:
            t2["models"] = list(dict.fromkeys(list(t.get("models") or []) + extra))
        roles = template_model_roles(files)
        if roles:
            t2["model_roles"] = roles
        out.append(t2)
    return out


def _iter_all(index: Any):
    from .mode_classifier import _iter_templates

    return _iter_templates(index)


# --- Civitai -------------------------------------------------------------------------

def civitai_enums_diff(store: NullStore, enums: dict) -> list[str]:
    """ActiveBaseModel families the stored list did not have. The first run
    stores the baseline and reports nothing."""
    current = [str(x) for x in (enums.get("ActiveBaseModel") or []) if x]
    if not current:
        return []
    prev = store.get_state("civitai.active_base_models")
    store.set_state("civitai.active_base_models", current)
    if not prev or not prev.get("value"):
        return []
    before = set(_loads(prev["value"]) or [])
    new = [f for f in current if f not in before]
    for f in new:
        store.family_seen("civitai", f)
    return new


def validate_civitai_filters(run: FeedRun, kind: str, values: list[str]) -> list[str]:
    """Drop filter values the enums do not list. Civitai answers an invalid
    filter with an EMPTY result and no error (research 37c556ab §8), so an
    unchecked typo would read as "nothing new today". Without enums the
    values pass through unchecked (fail soft)."""
    enums = run.civitai_enums or {}
    allowed = {"types": enums.get("ModelType"),
               "baseModels": enums.get("BaseModel") or enums.get("ActiveBaseModel")}.get(kind)
    if not allowed:
        return list(values)
    ok = [v for v in values if v in allowed]
    bad = [v for v in values if v not in allowed]
    if bad:
        st = run.stat("civitai")
        st.errors += len(bad)
        st.notes.append(f"invalid {kind} filter dropped: {', '.join(bad)}")
    return ok


def civitai_pages(run: FeedRun, params: dict, *, max_pages: int = 2):
    """Items over cursor pages. ``page*limit > 1000`` is a 429 on Civitai, so
    paging is by ``metadata.nextCursor`` only. Anonymous first; one retry
    with the token on 401/403."""
    st = run.stat("civitai")
    cursor = None
    for _ in range(max(1, max_pages)):
        p = dict(params, **({"cursor": cursor} if cursor else {}))
        status, body, _ = run.fetch("civitai", f"{CIVITAI_API}/models", p)
        if status in (401, 403):
            status, body, _ = run.fetch("civitai", f"{CIVITAI_API}/models", p,
                                        headers=run.auth("civitai"))
        data = _loads(body) if status == 200 else None
        if not isinstance(data, dict):
            return
        items = [i for i in (data.get("items") or []) if isinstance(i, dict)]
        st.items += len(items)
        yield from items
        cursor = (data.get("metadata") or {}).get("nextCursor")
        if not cursor or not items:
            return


# --- sizes and fits -------------------------------------------------------------------

_QUANT_WORDS = re.compile(
    r"(q[2-8]_k(?:_[sml])?|q[2-8]_[01]|iq[1-4]_\w+|nvfp4|mxfp4|fp8|int8|int4|w4a8|"
    r"w8a8|awq|gptq|bnb|4bit|8bit)", re.I)


def _quant_of(repo: str) -> Optional[str]:
    try:
        from .lineage import parse

        q = parse(repo).quant
        if q:
            return q
    except Exception:
        pass
    m = _QUANT_WORDS.search(repo or "")
    return m.group(1).upper() if m else None


def quant_size_gb(record: dict) -> tuple[Optional[float], str]:
    """On-disk size of a quant repo from the LIST record. GGUF publishes the
    file size; safetensors publishes params by dtype. Neither → unknown (a
    quant with no stated size is NEVER assumed to fit)."""
    g = record.get("gguf")
    if isinstance(g, dict) and g.get("totalFileSize"):
        try:
            return round(float(g["totalFileSize"]) / (1024 ** 3), 2), "gguf-file"
        except (TypeError, ValueError):
            pass
    from .catalog import _safetensors_footprint

    _, size_gb, _ = _safetensors_footprint(record)
    if size_gb:
        return size_gb, "safetensors-params"
    return None, "unknown"


def _params(record: dict) -> Optional[float]:
    """Parameter count a record states (GGUF ``total`` or safetensors
    ``total``), else None."""
    for k in ("gguf", "safetensors"):
        v = record.get(k)
        if isinstance(v, dict) and v.get("total"):
            try:
                return float(v["total"])
            except (TypeError, ValueError):
                continue
    return None


def gpu_fits(size_gb: Optional[float], detection: dict) -> list[str]:
    """Names of the servable GPUs this size fits on idle (0.9 × VRAM minus
    the desktop reserve — the same rule as catalog.rank's gate)."""
    if not size_gb:
        return []
    try:
        from okuro.capability import is_servable
    except Exception:
        def is_servable(g):
            return not g.get("is_display")
    out = []
    for g in detection.get("gpus", []) or []:
        if not is_servable(g):
            continue
        room = float(g.get("vram_gb", 0) or 0) - float(g.get("reserve_gb", 0) or 0)
        if size_gb <= room * 0.9:
            out.append(f"{g.get('name', 'GPU')} {int(float(g.get('vram_gb') or 0))}GB")
    return out


def _older_than(ts: Any, cutoff: datetime) -> bool:
    if not ts:
        return False
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return False
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt < cutoff


__all__ = [
    "DEFAULT_ORGS", "CIVITAI_TYPES", "HF_EXPAND", "SourceStats", "NullStore",
    "FeedStore", "FeedRun", "source_get", "comfy_templates_index",
    "template_models", "extract_template_models", "augmented_index",
    "civitai_enums_diff", "validate_civitai_filters", "civitai_pages",
    "quant_size_gb", "gpu_fits", "snapshot_delta",
]
