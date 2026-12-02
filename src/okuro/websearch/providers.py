# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Per-provider web-search adapters (Brave, Tavily, Exa, SearXNG) —
#   build one HTTP request from a normalized Query and parse the provider's
#   JSON into SearchResult rows. No network, no keyring, no chain logic here.
# index:
#   imports
#   class Query
#   class ProviderError / RateLimited
#   def _published
#   class Provider
#   class BraveProvider
#   class TavilyProvider
#   class ExaProvider
#   class SearxngProvider
#   PROVIDERS / BY_ENTRY
# AGENT_HEADER_END -->
"""Adapters: one request builder and one parser per search API.

Each adapter is pure — ``request(query, key)`` returns the HTTP call to make,
``parse(payload, query)`` turns the JSON body into :class:`SearchResult` rows.
The chain in :mod:`okuro.websearch.search` owns transport, timeouts, rate
gates and fall-through, so adapters are unit-tested against fixture bodies
with no network at all.

The KEY goes in a header for every provider, never the URL, for the same
reason as :mod:`okuro.keys.probes`: httpx logs request URLs at INFO.

``entry_id`` ties a keyed adapter to its key-catalog entry
(``okuro/keys/catalog.yaml``). The catalog owns chain ORDER and keyring
NAMES; this module owns only the wire format. SearXNG has no entry — it is
the keyless fallback the catalog names as ``web_search.fallback``.
"""

from __future__ import annotations

import datetime as _dt
from dataclasses import dataclass, field
from typing import Any, Optional

from .results import SNIPPET_MAX, SearchResult, clean_text

FRESHNESS = ("day", "week", "month", "year")
_FRESHNESS_DAYS = {"day": 1, "week": 7, "month": 31, "year": 365}


@dataclass(frozen=True)
class Query:
    text: str
    count: int = 8
    freshness: Optional[str] = None
    language: Optional[str] = None


class ProviderError(Exception):
    """A provider answered badly (HTTP error, bad JSON, every engine down).

    ``detail`` is a fixed phrase — a status code, an exception CLASS name or
    a provider-reported reason — never a raw exception string, which can echo
    request data.
    """

    status = "error"

    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


class RateLimited(ProviderError):
    status = "rate_limited"

    def __init__(self, detail: str, retry_after: Optional[str] = None):
        super().__init__(detail)
        self.retry_after = retry_after


@dataclass(frozen=True)
class Request:
    method: str
    url: str
    headers: dict = field(default_factory=dict)
    params: dict = field(default_factory=dict)
    json: Optional[dict] = None


def _published(value: Any) -> Optional[str]:
    """ISO date (YYYY-MM-DD) when the value parses as a timestamp, the raw
    phrase otherwise ("3 days ago"), None when absent."""
    if value in (None, "", 0):
        return None
    text = str(value).strip()
    candidate = text.replace("Z", "+00:00")
    try:
        return _dt.datetime.fromisoformat(candidate).date().isoformat()
    except ValueError:
        pass
    try:
        return _dt.date.fromisoformat(text[:10]).isoformat()
    except ValueError:
        pass
    try:  # RFC 2822 ("Tue, 02 Sep 2025 08:00:00 GMT")
        from email.utils import parsedate_to_datetime

        return parsedate_to_datetime(text).date().isoformat()
    except (TypeError, ValueError, IndexError):
        return clean_text(text, 64) or None


class Provider:
    """Base adapter. Subclasses set the class attributes and two methods."""

    name: str = ""
    label: str = ""
    entry_id: Optional[str] = None  # key-catalog entry, None = keyless
    min_interval: float = 0.0  # seconds between calls on one key
    timeout: float = 10.0
    supports_language: bool = False
    supports_freshness: bool = True

    def request(self, q: Query, key: Optional[str]) -> Request:  # pragma: no cover
        raise NotImplementedError

    def parse(self, payload: Any, q: Query) -> list[SearchResult]:  # pragma: no cover
        raise NotImplementedError

    # shared helpers -----------------------------------------------------

    def _row(self, title: Any, url: Any, snippet: Any, *, source: Optional[str] = None,
             published: Any = None) -> Optional[SearchResult]:
        u = str(url or "").strip()
        if not u.startswith(("http://", "https://")):
            return None
        return SearchResult(
            title=clean_text(title, 300) or u,
            url=u,
            snippet=clean_text(snippet, SNIPPET_MAX),
            source=source or self.name,
            published=_published(published),
        )


class BraveProvider(Provider):
    name = "brave"
    label = "Brave Search API"
    entry_id = "brave_search"
    # Plan limit measured 2026-09-22: ~1 request/second per key.
    min_interval = 1.1
    supports_language = True
    URL = "https://api.search.brave.com/res/v1/web/search"
    _FRESH = {"day": "pd", "week": "pw", "month": "pm", "year": "py"}

    def request(self, q: Query, key: Optional[str]) -> Request:
        params: dict[str, Any] = {"q": q.text, "count": min(q.count, 20)}
        if q.freshness:
            params["freshness"] = self._FRESH[q.freshness]
        if q.language:
            params["search_lang"] = q.language.split("-")[0].lower()
        return Request(
            "GET", self.URL,
            headers={"Accept": "application/json", "X-Subscription-Token": key or ""},
            params=params,
        )

    def parse(self, payload: Any, q: Query) -> list[SearchResult]:
        web = (payload or {}).get("web") or {}
        out: list[SearchResult] = []
        for item in web.get("results") or []:
            snippet = item.get("description") or " ".join(item.get("extra_snippets") or [])
            row = self._row(item.get("title"), item.get("url"), snippet,
                            published=item.get("page_age") or item.get("age"))
            if row:
                out.append(row)
        return out


class TavilyProvider(Provider):
    name = "tavily"
    label = "Tavily"
    entry_id = "tavily"
    min_interval = 0.0
    URL = "https://api.tavily.com/search"

    def request(self, q: Query, key: Optional[str]) -> Request:
        body: dict[str, Any] = {
            "query": q.text,
            "max_results": min(q.count, 20),
            "search_depth": "basic",
            "topic": "general",
        }
        if q.freshness:
            body["time_range"] = q.freshness
        return Request(
            "POST", self.URL,
            headers={"Accept": "application/json", "Authorization": f"Bearer {key or ''}"},
            json=body,
        )

    def parse(self, payload: Any, q: Query) -> list[SearchResult]:
        out: list[SearchResult] = []
        for item in (payload or {}).get("results") or []:
            row = self._row(item.get("title"), item.get("url"), item.get("content"),
                            published=item.get("published_date"))
            if row:
                out.append(row)
        return out


class ExaProvider(Provider):
    name = "exa"
    label = "Exa"
    entry_id = "exa"
    min_interval = 0.0
    URL = "https://api.exa.ai/search"

    def request(self, q: Query, key: Optional[str], *, now: Optional[_dt.datetime] = None) -> Request:
        body: dict[str, Any] = {
            "query": q.text,
            "numResults": min(q.count, 20),
            "type": "auto",
            "contents": {"highlights": True},
        }
        if q.freshness:
            ref = now or _dt.datetime.now(_dt.timezone.utc)
            start = ref - _dt.timedelta(days=_FRESHNESS_DAYS[q.freshness])
            body["startPublishedDate"] = start.strftime("%Y-%m-%dT%H:%M:%S.000Z")
        return Request(
            "POST", self.URL,
            headers={"Accept": "application/json", "x-api-key": key or ""},
            json=body,
        )

    def parse(self, payload: Any, q: Query) -> list[SearchResult]:
        out: list[SearchResult] = []
        for item in (payload or {}).get("results") or []:
            highlights = item.get("highlights") or []
            snippet = " … ".join(str(h) for h in highlights) or item.get("summary") or item.get("text")
            row = self._row(item.get("title"), item.get("url"), snippet,
                            published=item.get("publishedDate"))
            if row:
                out.append(row)
        return out


class SearxngProvider(Provider):
    """The bundled, keyless SearXNG — loopback only, JSON format enabled."""

    name = "searxng"
    label = "Bundled SearXNG"
    entry_id = None
    min_interval = 0.0
    timeout = 15.0  # SearXNG waits on several upstream engines
    supports_language = True

    def __init__(self, base_url: str = "http://127.0.0.1:13338"):
        self.base_url = base_url.rstrip("/")

    def request(self, q: Query, key: Optional[str] = None) -> Request:
        params: dict[str, Any] = {"q": q.text, "format": "json", "pageno": 1}
        if q.freshness:
            params["time_range"] = q.freshness
        if q.language:
            params["language"] = q.language
        return Request("GET", f"{self.base_url}/search",
                       headers={"Accept": "application/json"}, params=params)

    def parse(self, payload: Any, q: Query) -> list[SearchResult]:
        payload = payload or {}
        out: list[SearchResult] = []
        for item in payload.get("results") or []:
            engines = item.get("engines") or ([item["engine"]] if item.get("engine") else [])
            source = "searxng:" + "+".join(sorted(str(e) for e in engines)) if engines else "searxng"
            row = self._row(item.get("title"), item.get("url"), item.get("content"),
                            source=source,
                            published=item.get("publishedDate") or item.get("pubdate"))
            if row:
                out.append(row)
        if not out:
            dead = payload.get("unresponsive_engines") or []
            if dead:
                reasons = ", ".join(
                    f"{d[0]} ({clean_text(d[1], 60)})" if isinstance(d, (list, tuple)) and len(d) > 1
                    else clean_text(d, 60)
                    for d in dead[:6]
                )
                raise ProviderError(f"every SearXNG engine failed: {reasons}")
        return out


BRAVE = BraveProvider()
TAVILY = TavilyProvider()
EXA = ExaProvider()

#: Keyed adapters by key-catalog entry id. A catalog entry in the web_search
#: category with no adapter here is reported as an attempt, never silently used.
BY_ENTRY: dict[str, Provider] = {p.entry_id: p for p in (BRAVE, TAVILY, EXA) if p.entry_id}

#: Every provider name a caller may force.
PROVIDER_NAMES: tuple[str, ...] = ("brave", "tavily", "exa", "searxng")
