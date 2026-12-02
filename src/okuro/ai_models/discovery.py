# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: OSS model discovery — query HF Hub + Civitai into CatalogEntry list.
# index:
#   imports
#   def http_status / _get_json
#   def search_hf
#   def search_civitai
#   def discover
# AGENT_HEADER_END -->
"""Discovery clients — turn a user's intent into ranked-able CatalogEntry
records by querying HuggingFace Hub and Civitai.

Best-effort + model-agnostic: network failures return [] (never raise), auth
is optional (anonymous discovery works; a token only lifts rate limits and
unlocks gated models). All HTTP goes through ``_get_json`` so callers/tests
can substitute canned payloads without live calls.
"""

from __future__ import annotations

import json
import urllib.parse
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Optional

from . import source_http
from .catalog import CatalogEntry, from_civitai_model, from_hf_model
from .credentials import auth_header
from .source_http import user_agent

_HF_API = "https://huggingface.co/api/models"
_CIVITAI_API = "https://civitai.com/api/v1/models"

#: Every request identifies okuro — through THE one client
#: (``source_http.user_agent``), never a string of this module's own.
#:
#: THIS IS WHY CIVITAI DISCOVERY HAS ALWAYS RETURNED ZERO. Civitai sits behind
#: Cloudflare, and Cloudflare answers the default `Python-urllib/3.x` agent
#: with 403 and `error code: 1010` — a browser-integrity block, before any
#: credential is even looked at. Measured 2026-09-15 against the live endpoint:
#: identical URL and identical Bearer token, 403 with the default agent and 200
#: with `curl/8.5.0`, `Mozilla/5.0` or this string. A prior session recorded the
#: symptom as "Civitai needs a token"; the token was never the cause, and adding
#: one changed nothing because the request never reached the API. The
#: downloader kept the default agent until 2026-10-16 (task-20261016-092045
#: step 6.1: 403 on every Civitai pull) — the reason the agent now has ONE home.
_PURPOSE = "model-source"
_USER_AGENT = user_agent(_PURPOSE)


#: The HTTP status of the newest request inside :func:`http_status` — how a
#: caller that needs it (acquire.pull_model) tells "the source answered: no
#: such model" (permanent) from "no answer" (transient) without changing the
#: best-effort ``None`` every other caller relies on.
_STATUS: ContextVar[Optional[dict]] = ContextVar("discovery_http_status", default=None)


@contextmanager
def http_status():
    """``with http_status() as st:`` — ``st["code"]`` is the HTTP status of the
    newest request made inside (absent when no request got an answer)."""
    st: dict = {}
    token = _STATUS.set(st)
    try:
        yield st
    finally:
        _STATUS.reset(token)


def _note_status(code: Optional[int]) -> None:
    st = _STATUS.get()
    if st is not None:
        if code is None:
            st.pop("code", None)
        else:
            st["code"] = int(code)


def _get_json(
    url: str,
    params: Optional[dict] = None,
    headers: Optional[dict] = None,
    timeout: int = 15,
) -> Any:
    """GET JSON through THE one client (``source_http``: its User-Agent,
    redirects that keep a token on its own host). Returns the parsed body, or
    None on any error (best-effort). Inside :func:`http_status` the answer's
    status is recorded."""
    if params:
        # Civitai accepts repeated + spaces; urlencode with quote_via handles both.
        url = f"{url}?{urllib.parse.urlencode(params, doseq=True)}"
    _note_status(None)
    try:
        with source_http.client(_PURPOSE, timeout=timeout).open(url, headers=headers) as resp:
            _note_status(resp.status)
            return json.loads(resp.read())
    except source_http.SourceHTTPError as exc:
        _note_status(exc.status)
        return None
    except (ValueError, OSError):
        return None


#: Fields requested from the HF list endpoint.
#:
#: `expand` REPLACES `full=true` rather than adding to it — measured against
#: the live API on 2026-09-15, a request carrying both returns only the
#: expanded fields. So this list must name everything `catalog.from_hf_model`
#: reads, and it does. The reason to move off `full=true` at all is
#: `safetensors`: it is the only place HF publishes an exact parameter count
#: and dtype breakdown on a LIST response, and without it every vision, 3d,
#: music and video candidate arrives with no footprint and is dropped by the
#: runnability gate before anyone sees it.
#: D3 adds `gguf` (file size of a GGUF repo — the quant-fit number). The
#: list lives in feeds.HF_EXPAND so the list, detail and tree reads agree.
from .feeds import HF_EXPAND as _HF_EXPAND  # noqa: E402


def search_hf(
    query: Optional[str] = None,
    *,
    pipeline_tag: Optional[str] = None,
    filter_tag: Optional[str] = None,
    limit: int = 20,
    sort: str = "downloads",
    storage=None,
    get_json=None,
    classify_kw: Optional[dict] = None,
) -> list[CatalogEntry]:
    """Search HuggingFace Hub → CatalogEntry list (empty on failure).

    ``filter_tag`` selects by a free tag (``lipsync``, ``s2v``) — the long
    tail HF has no pipeline_tag for. ``get_json`` / ``classify_kw`` are the
    daily feed run's counted transport and classifier inputs (D3).
    """
    params: dict[str, Any] = {
        "limit": limit,
        "sort": sort,
        "direction": -1,
        "expand": list(_HF_EXPAND),
    }
    if query:
        params["search"] = query
    if pipeline_tag:
        params["pipeline_tag"] = pipeline_tag
    if filter_tag:
        params["filter"] = filter_tag
    data = (get_json or _get_json)(
        _HF_API, params, headers=auth_header("huggingface", storage))
    if not isinstance(data, list):
        return []
    return [from_hf_model(m, **(classify_kw or {})) for m in data if isinstance(m, dict)]


def search_civitai(
    query: Optional[str] = None,
    *,
    types: Optional[list[str]] = None,
    limit: int = 20,
    sort: str = "Most Downloaded",
    nsfw: bool = False,
    storage=None,
    get_json=None,
    templates_index=None,
    host: Optional[str] = None,
    period: Optional[str] = None,
    pages: int = 1,
) -> list[CatalogEntry]:
    """Search Civitai → CatalogEntry list (empty on failure).

    ``host``: which of Civitai's own hosts to ask (a category's ``host``, e.g.
    its mirror) — only one of ``sources.Civitai.token_hosts()``, the hosts the
    Civitai token may go to; anything else raises ``ValueError``. The
    entries' page links point at that host. ``period`` (Day, Week, Month,
    Year, AllTime) bounds the ranking ``sort`` reads; ``pages`` follows
    Civitai's ``nextCursor`` (its only paging past 1,000 results)."""
    api, page_root = civitai_endpoints(host)
    params: dict[str, Any] = {"limit": limit, "sort": sort, "nsfw": str(nsfw).lower()}
    if query:
        params["query"] = query
    if types:
        params["types"] = types  # doseq → repeated ?types=Checkpoint&types=LORA
    if period:
        params["period"] = period
    out: list[CatalogEntry] = []
    cursor = None
    for _ in range(max(1, int(pages or 1))):
        data = (get_json or _get_json)(
            api, dict(params, **({"cursor": cursor} if cursor else {})),
            headers=auth_header("civitai", storage))
        if not isinstance(data, dict):
            break
        items = data.get("items")
        if not isinstance(items, list) or not items:
            break
        out += [from_civitai_model(m, templates_index=templates_index, page_root=page_root)
                for m in items if isinstance(m, dict)]
        cursor = (data.get("metadata") or {}).get("nextCursor")
        if not cursor:
            break
    return out


def civitai_endpoints(host: Optional[str] = None) -> tuple[str, str]:
    """``(api, page_root)`` of one of Civitai's own hosts (default
    civitai.com). Only a host the Civitai token may go to
    (``sources.Civitai.token_hosts()``) — never another, or the token would."""
    if not host:
        return _CIVITAI_API, "https://civitai.com/models"
    from .sources import Civitai

    h = str(host).strip().lower()
    hosts = Civitai.token_hosts()
    if h not in hosts:
        raise ValueError(f"{host!r} is not one of Civitai's own hosts {hosts}")
    return f"https://{h}/api/v1/models", f"https://{h}/models"


#: Base repos read for one entry's modality, at most (a merge names a few).
_BASE_READS = 3


def hf_base_modes(storage=None, *, get_json=None):
    """``base_repo -> modes | None``: a base model's modes from ITS OWN HF
    record (pipeline_tag, tags, GGUF header), classified with no base lookup
    of its own — one hop, never a chain. At most :data:`_BASE_READS` reads per
    lookup; a read that fails is None (no evidence), never an error."""
    from . import mode_classifier as C

    get = get_json or _get_json
    seen: dict[str, Optional[list[str]]] = {}

    def lookup(base: str) -> Optional[list[str]]:
        base = (base or "").strip()
        if not base or "/" not in base:
            return None
        if base not in seen:
            if len(seen) >= _BASE_READS:
                return None
            rec = get(f"{_HF_API}/{base}", {"full": "true"},
                      headers=auth_header("huggingface", storage))
            seen[base] = (C.classify(C.evidence_from_hf(rec)).modes
                          if isinstance(rec, dict) else None)
        return seen[base]

    return lookup


def get_hf_model(repo_id: str, storage=None) -> Optional[CatalogEntry]:
    """Fetch one HF model's detail → CatalogEntry (None on failure).

    The entry's modality comes from the repo's own record first — its
    pipeline_tag, its tags, the GGUF header HF read (``mode_classifier``).
    When that says nothing (a quant upload: no pipeline_tag, tags ``gguf``
    only), its BASE model's record is read (:func:`hf_base_modes`) — the
    evidence the uploader's card names. Still nothing: ``unknown``, never a
    guess from the name.
    """
    data = _get_json(
        f"{_HF_API}/{repo_id}",
        {"full": "true"},
        headers=auth_header("huggingface", storage),
    )
    if not isinstance(data, dict):
        return None
    entry = from_hf_model(data)
    if entry.modality == "unknown" and entry.base_models:
        entry = from_hf_model(data, base_lookup=hf_base_modes(storage))
    return entry


def get_civitai_model(model_id: str | int, storage=None) -> Optional[CatalogEntry]:
    """Fetch one Civitai model's detail → CatalogEntry (None on failure)."""
    data = _get_json(
        f"{_CIVITAI_API}/{model_id}", headers=auth_header("civitai", storage)
    )
    return from_civitai_model(data) if isinstance(data, dict) else None


def resolve_entry(catalog_id: str, storage=None) -> Optional[CatalogEntry]:
    """Resolve a model reference (``ai_models.refs`` grammar) to the
    CatalogEntry of its REPO via detail fetch — a file the reference names is
    the caller's (``pull_model(file=)``). None for an unreadable reference."""
    from .refs import InvalidModelRef, parse_model_ref

    try:
        ref = parse_model_ref(catalog_id)
    except InvalidModelRef:
        return None
    from .sources import adapter

    a = adapter(ref.source)
    return a.entry(ref.repo, storage) if a is not None else None


# modality → which source(s) to query
_MODALITY_SOURCES = {
    "text": ("hf",),
    "embedding": ("hf",),
    "audio": ("hf",),
    "image": ("civitai", "hf"),
    "video": ("civitai", "hf"),
    # P4 — closes interpretation gap (e): vision and 3d had no source at all,
    # so `discover(modality='3d')` fell through to querying both sources with
    # no pipeline hint and returned the generic text firehose.
    "vision": ("hf",),
    "3d": ("hf",),
}

# modality → HF pipeline_tag hint. Every tag verified live 2026-09-15.
_MODALITY_HF_PIPELINE = {
    "text": "text-generation",
    "embedding": "feature-extraction",
    "audio": "text-to-speech",
    "image": "text-to-image",
    "video": "image-to-video",
    "vision": "image-text-to-text",
    "3d": "image-to-3d",
}


# Discovery sort mode → per-source sort key. "trending" is the "new AND
# broadly reviewed" feed (HF trendingScore / Civitai Highest Rated) — models
# gaining traction now, which is what the weekly scan wants: fresh releases
# people are actually adopting, not the pure-recency firehose ("new" =
# createdAt, mostly test uploads) nor the all-time leaderboard ("popular").
_SORT_MAP = {
    "popular": {"hf": "downloads", "civitai": "Most Downloaded"},
    "trending": {"hf": "trendingScore", "civitai": "Highest Rated"},
    "new": {"hf": "createdAt", "civitai": "Newest"},
}


# --- the wanted categories --------------------------------------------------
#
# D3 (Discovery v2): the HF buckets are no longer a hand list. One category
# per MODE of the registry (okuro.ai_models.modes), its selectors derived from
# that mode's own source vocabulary — so a mode added to the registry is
# queried the next morning with no second edit, and the measured blind spots
# (image-text-to-video, lipsync, voice clone, sfx, upscale; audit 059a82c4 §3)
# are covered by construction. Around them: the variant bucket (abliterated
# text) and the feed categories (org watchlist, recent ComfyUI templates,
# Civitai Newest/Day, the lab shelf). An installed extension may add buckets
# of its own (okuro.extensions.add_discovery_categories).
#
# One entry = one source query family. Fields:
#   name          the category, and what lands in model_discoveries.category
#   source        "hf" | "civitai" | "hf-org" | "comfy-templates" | "civitai-newest"
#                 | "hf-shelf"
#   mode          hf mode categories: keep only candidates classified into it
#   modality      what rank() filters on; omit to take the source's own verdict
#   pipeline_tag  hf only — a string or a list, each fetched and merged
#   filter_tag    hf only — free tags (``filter=``), each fetched and merged
#   sorts         hf only — every listed HF sort is fetched (createdAt AND
#                 trendingScore: new releases and rising ones)
#   tree          read the HF model tree for candidates too big for any GPU
#   query         free-text search, both sources
#   types         civitai only (plus the source's own content flag, sent as
#                 search_civitai's default: okuro asks for safe results)
#   host          civitai only: which of Civitai's own hosts to ask
#                 (civitai_endpoints; default civitai.com)
#   sorts         civitai: every listed ranking is read — a Civitai sort name,
#                 or {"sort", "period"[, "query"]} (Most Downloaded over the
#                 Month …; its own query replaces the category's);
#                 default the run's own sort, all time. One fixed all-time
#                 ranking returns the same page every day: MEASURED 2026-10-28
#                 a bucket read that way held 9 models after a week, where
#                 Most Downloaded/Month offered 83 on two pages.
#   pages         civitai: pages per ranking (cursor paging; default 1)
#   limit         civitai: results per page (Civitai allows 100)
#   requires_tags keep only candidates carrying one of these variant tags
#   min_downloads override the reputation floor for THIS bucket only
#   budget        new rows this category may publish per run (default: k)
#
# `requires_tags` is NOT the drop ruling 3 forbids: it keeps a dedicated bucket
# on topic. Nothing it excludes is lost, because the plain bucket for the same
# modality runs with no tag filter at all and the toggle is what hides a
# variant at READ time.
#
# ORDER IS MEANINGFUL: the first category that publishes a candidate in a run
# owns it, so a variant model that the generic query happens to surface lands
# in the plain bucket with its tags on it rather than being written twice.
CATEGORIES_CONVENTION_KEY = "ai_models.discovery_categories"

#: HF sorts every mode category reads.
MODE_SORTS = ("createdAt", "trendingScore")

#: Reputation floor per legacy bucket, carried over from the P4 buckets (music
#: 500, 3d 100). A mode whose ONLY vocabulary is free-text synonyms is the
#: long tail (lipsync, voice clone, sfx): adoption there is two orders of
#: magnitude lower (research 37c556ab §2b), so its floor is 100.
_MODALITY_MIN_DOWNLOADS = {"audio": 500, "3d": 100}
_LONG_TAIL_MIN_DOWNLOADS = 100


def mode_categories() -> list[dict]:
    """One HF category per registry mode, selectors derived from its sources.

    A mode is queried by its ``hf-pipeline:`` and ``hf-tag:`` words; a mode
    with neither is queried by its ``synonym:`` free tags. A mode with no HF
    vocabulary at all gets no HF category (nothing to ask HF for).
    """
    from . import modes as _modes

    out: list[dict] = []
    for m in _modes.MODES.values():
        def words(prefix: str) -> list[str]:
            return [s.split(":", 1)[1] for s in m.sources
                    if s.startswith(prefix + ":") and "(" not in s]

        pipes, tags = words("hf-pipeline"), words("hf-tag")
        long_tail = not pipes and not tags
        if long_tail:
            tags = words("synonym")
        if not pipes and not tags:
            continue
        cat = {"name": m.id, "source": "hf", "mode": m.id,
               "pipeline_tag": pipes, "filter_tag": tags,
               "sorts": list(MODE_SORTS), "tree": True}
        floor = (_LONG_TAIL_MIN_DOWNLOADS if long_tail
                 else _MODALITY_MIN_DOWNLOADS.get(m.modality))
        if floor:
            cat["min_downloads"] = floor
        out.append(cat)
    return out


#: Buckets that are not a mode: a variant of one (abliterated text). Owner
#: decision 2026-10-20: okuro ships no bucket for content it hides from every
#: view (okuro.ai_models.hidden).
VARIANT_CATEGORIES: tuple[dict, ...] = (
    {"name": "text-abliterated", "source": "hf", "modality": "text",
     "pipeline_tag": "text-generation", "query": "abliterated",
     "requires_tags": ["abliterated", "uncensored"], "min_downloads": 100},
)

#: Release feeds that are not a marketplace query (feeds.FeedRun.search).
#: The org watchlist and the template feed are trusted by construction, so
#: their reputation floor is 0; Civitai Newest/Day is a day old by definition,
#: so download counts cannot gate it either — the per-run budget does.
FEED_SOURCES: tuple[str, ...] = ("hf-org", "comfy-templates", "civitai-newest", "hf-shelf")

FEED_CATEGORIES: tuple[dict, ...] = (
    {"name": "org-watch", "source": "hf-org", "min_downloads": 0, "tree": True,
     "budget": 12},
    {"name": "comfy-templates", "source": "comfy-templates", "min_downloads": 0,
     "tree": True, "budget": 12},
    {"name": "civitai-newest", "source": "civitai-newest", "min_downloads": 0,
     "budget": 6},
    # The proven-model shelf (feeds.SHELF_ORGS): the most downloaded text,
    # code and vision models of the major labs, not only this month's news.
    # The usual reputation floor applies; its own tree reads re-admit the
    # lab originals too big in bf16 (feeds.SHELF_RESCUE_BUDGET).
    {"name": "lab-shelf", "source": "hf-shelf", "tree": True, "budget": 30},
)


def _default_categories() -> tuple[dict, ...]:
    return tuple(mode_categories()) + VARIANT_CATEGORIES + FEED_CATEGORIES


DEFAULT_CATEGORIES: tuple[dict, ...] = _default_categories()


def categories() -> list[dict]:
    """The wanted categories — the host's override, else the shipped default —
    plus any an installed extension adds (okuro.extensions), each once.

    A malformed override falls back to the default rather than scanning
    nothing: a typo in a config key must not silently turn the weekly scan off.
    """
    base = _configured_categories()
    names = {c.get("name") for c in base}
    from okuro import extensions

    return base + [c for c in extensions.discovery_categories() if c.get("name") not in names]


def _configured_categories() -> list[dict]:
    try:
        from okuro.yu.conventions import get_convention

        raw = get_convention(CATEGORIES_CONVENTION_KEY, None)
    except Exception:
        raw = None
    if not raw:
        return [dict(c) for c in DEFAULT_CATEGORIES]
    if not isinstance(raw, list) or not all(
            isinstance(c, dict) and c.get("name") for c in raw):
        import logging

        logging.getLogger("okuro.ai_models.discovery").warning(
            "%s must be a list of {name, source, ...} — using the shipped default",
            CATEGORIES_CONVENTION_KEY)
        return [dict(c) for c in DEFAULT_CATEGORIES]
    return [dict(c) for c in raw]


def search_category(cat: dict, *, limit: int = 20, sort: str = "trending",
                    storage=None,
                    search_hf_fn=None, search_civitai_fn=None,
                    ctx=None) -> list[CatalogEntry]:
    """Fetch one category from its declared source. Deduped by catalog_id.

    Gathering only — the gate is :func:`catalog.rank` and the tag filter is the
    caller's, so this function can be checked against a live source without a
    database or a ranking policy in the way. ``ctx`` is the daily feed run
    (:class:`okuro.ai_models.feeds.FeedRun`): its counted transport, its
    classifier inputs, and the feed-only sources.
    """
    hf_fn = search_hf_fn or search_hf
    civitai_fn = search_civitai_fn or search_civitai
    sortmap = _SORT_MAP.get(sort, _SORT_MAP["popular"])
    query = cat.get("query") or None
    seen: set[str] = set()
    out: list[CatalogEntry] = []
    src = cat.get("source") or "hf"
    extra_hf: dict = {}
    extra_cv: dict = {}
    if ctx is not None:
        extra_hf = {"get_json": ctx.json_getter("hf-modes"),
                    "classify_kw": ctx.classify_kw()}
        extra_cv = {"get_json": ctx.json_getter("civitai"),
                    "templates_index": ctx.templates_index}

    if src in FEED_SOURCES:
        batches = [ctx.search(cat, limit=limit)] if ctx is not None else []
    elif src == "civitai":
        types = cat.get("types") or None
        if ctx is not None and types:
            from .feeds import validate_civitai_filters

            types = validate_civitai_filters(ctx, "types", list(types)) or None
            if not types:
                return []  # every filter invalid: asking would be a silent empty
        if cat.get("host"):
            extra_cv = {**extra_cv, "host": cat["host"]}
        batches = []
        for spec in (cat.get("sorts") or [sortmap["civitai"]]):
            spec = spec if isinstance(spec, dict) else {"sort": spec}
            paging = {k: v for k, v in (("period", spec.get("period")),
                                         ("pages", cat.get("pages"))) if v}
            batches.append(civitai_fn(
                spec.get("query", query), types=types, limit=int(cat.get("limit") or limit),
                sort=spec.get("sort") or sortmap["civitai"], nsfw=bool(cat.get("nsfw")),
                storage=storage, **extra_cv, **paging))
    else:
        def _list(v):
            return list(v) if isinstance(v, (list, tuple)) else ([v] if v else [])

        selectors = ([("pipeline_tag", t) for t in _list(cat.get("pipeline_tag"))]
                     + [("filter_tag", t) for t in _list(cat.get("filter_tag"))])
        if not selectors:
            selectors = [("pipeline_tag", None)]
        sorts = list(cat.get("sorts") or [sortmap["hf"]])
        batches = [hf_fn(query, **{kind: tag}, limit=limit, sort=s,
                         storage=storage, **extra_hf)
                   for s in sorts for kind, tag in selectors]

    for found in batches:
        for e in found or []:
            if e.catalog_id in seen:
                continue
            seen.add(e.catalog_id)
            out.append(e)
    return out


def discover(
    query: Optional[str] = None,
    *,
    modality: Optional[str] = None,
    limit: int = 20,
    sort: str = "popular",
    storage=None,
) -> list[CatalogEntry]:
    """Unified discovery across the sources appropriate for ``modality``.

    Routes by modality (text→HF, image→Civitai+HF); dedupes by catalog_id.
    ``sort='new'`` surfaces recently-published models instead of the popular
    default. Ranking (catalog.rank) is a separate concern — this only gathers.
    """
    sources = _MODALITY_SOURCES.get(modality or "", ("hf", "civitai"))
    sortmap = _SORT_MAP.get(sort, _SORT_MAP["popular"])
    seen: set[str] = set()
    out: list[CatalogEntry] = []
    for src in sources:
        if src == "hf":
            found = search_hf(
                query,
                pipeline_tag=_MODALITY_HF_PIPELINE.get(modality or ""),
                limit=limit,
                sort=sortmap["hf"],
                storage=storage,
            )
        else:
            found = search_civitai(query, limit=limit, sort=sortmap["civitai"], storage=storage)
        for e in found:
            if e.catalog_id in seen:
                continue
            seen.add(e.catalog_id)
            out.append(e)
    return out
