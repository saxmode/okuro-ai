# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro.websearch — web search for agents: the provider chain
#   (user's key → bundled SearXNG → none), web_fetch behind the SSRF guard,
#   and the bundled-SearXNG installer/service.
# index: imports | __all__
# AGENT_HEADER_END -->
"""okuro web search.

    from okuro.websearch import web_search, web_fetch

    resp = web_search("rust async runtimes", count=5, freshness="year")
    resp.provider          # "brave" | "tavily" | "exa" | "searxng" | None
    resp.results[0].url
    page = web_fetch(resp.results[0].url)
    page.title, page.text  # readable text; page.public() fences it as data

Modules: :mod:`.search` (chain), :mod:`.providers` (adapters),
:mod:`.fetch` (guarded fetch), :mod:`.readable` (HTML → text),
:mod:`.searxng` (bundled SearXNG), :mod:`.ratelimit`, :mod:`.results`.
"""

from .fetch import FetchRefused, FetchResult, web_fetch
from .results import Attempt, SearchResponse, SearchResult
from .search import web_search

__all__ = [
    "Attempt",
    "FetchRefused",
    "FetchResult",
    "SearchResponse",
    "SearchResult",
    "web_fetch",
    "web_search",
]
