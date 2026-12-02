# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The OpenAlex REST client of library discover — batch work lookups
#   by DOI (arXiv ids go in as their 10.48550 DOI), a title search as the
#   last resort, an OA works search for the openalex connector; a token
#   bucket under the per-second limit, retries, the daily credit budget read
#   from the response headers, and the optional key (keyring) / mailto
#   (convention). No okuro state here — quality.py turns works into tiers.
# index: limits + costs | class TokenBucket | class BudgetExhausted | def http_get |
#        def get_json | def lookup_dois | def search_title | def search_works |
#        def work_keys | def norm_doi | def arxiv_doi | def abstract_text | Usage
# AGENT_HEADER_END -->
"""OpenAlex (https://api.openalex.org) — free, CC0 data.

Verified live from this host 2026-10-13 (keyless):

    GET /works?filter=doi:10.17487/RFC6749|10.48550/arXiv.1706.03762&select=…&per_page=100
        → 200, both works. The doi filter matches ANY location's DOI, so an
          arXiv id resolves through 10.48550/arxiv.<id> (the work's own doi
          may be a different one). Cost header x-ratelimit-credits-used: 1.
    GET /works?filter=locations.landing_page_url:http://arxiv.org/abs/1706.03762 → 200, 1 credit
    GET /works?filter=ids.isbn:… and filter=isbn:… → 400 "not a valid field": OpenAlex
        has NO ISBN filter — books without a DOI fall back to the title.
    GET /works?filter=title.search:"…" → 200, 10 credits (a search, not a filter)
    GET /works?search=("a" OR "b")&filter=is_oa:true,is_retracted:false,type:article|book|…,
          primary_location.source.type:journal|conference|ebook platform|book series,
          best_oa_location.license:cc-by|… → 200, 10 credits
    Budget headers: x-ratelimit-limit 1000 (credits/day keyless; a free key is
    10×), x-ratelimit-remaining, x-ratelimit-reset (s to midnight UTC).
    Docs (help.openalex.org, updated 2026-10-12): 10 req/s keyless, 30 with a
    key; up to 100 OR values per filter; per_page ≤ 100; singleton GETs free.

Two measured data hazards the callers handle: works are sometimes mis-merged
(BERT's record carries unrelated LIPIcs/OASIcs journal DOIs with
is_published = null), and an arXiv record can carry a wrong title
(2005.11401). So a published version needs an explicit is_published /
publishedVersion flag, and every match carries a title-similarity confidence.

Auth: ``Authorization: Bearer <key>`` when the keyring holds
``openalex-api-key`` (never in a URL); ``mailto=`` only when the convention
``library.openalex_mailto`` is set — never the owner's address by default.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Iterable, Optional

from okuro.library.discover.connectors import base
from okuro.library.discover.connectors.base import FetchError, HttpResult

log = logging.getLogger("okuro.library.discover.openalex")

API = "https://api.openalex.org"
#: keyring entry holding an optional OpenAlex API key
KEY_NAME = "openalex-api-key"
#: requests per second (docs): keyless / with a key
RATE_KEYLESS, RATE_KEYED = 10.0, 30.0
#: ids per batched filter call — the docs allow 100; 50 keeps the URL short
BATCH = 50
#: credits per call (docs "Example costs", measured in x-ratelimit-credits-used)
CREDITS_FILTER, CREDITS_SEARCH = 1, 10
#: the keyless daily budget measured on 2026-10-13 (x-ratelimit-limit)
KEYLESS_DAILY_CREDITS = 1000
RETRIES = 3
TIMEOUT_S = 30.0

#: fields a quality lookup needs
SELECT_QUALITY = ("id,doi,title,type,publication_year,cited_by_count,is_retracted,"
                  "primary_location,locations,best_oa_location,ids")
#: + what a search result needs to become a Candidate
SELECT_SEARCH = SELECT_QUALITY + ",authorships,abstract_inverted_index,language"


class BudgetExhausted(FetchError):
    """The day's OpenAlex credits are spent (429 with nothing remaining)."""


class TokenBucket:
    """``rate`` tokens per second, at most ``capacity`` banked. ``take()``
    blocks until a token is free. Clock and sleep are injectable for tests."""

    def __init__(self, rate: float, capacity: Optional[float] = None, *,
                 clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        self.rate = float(rate)
        self.capacity = float(capacity if capacity is not None else rate)
        self.tokens = self.capacity
        self.clock, self.sleep = clock, sleep
        self.at = clock()
        self._lock = threading.Lock()

    def take(self) -> float:
        """Take one token; returns the seconds waited."""
        with self._lock:
            now = self.clock()
            self.tokens = min(self.capacity, self.tokens + (now - self.at) * self.rate)
            self.at = now
            if self.tokens >= 1:
                self.tokens -= 1
                return 0.0
            wait = (1 - self.tokens) / self.rate
            self.tokens = 0.0
            self.at = now + wait
        self.sleep(wait)
        return wait


_bucket: Optional[TokenBucket] = None
_bucket_lock = threading.Lock()


def _get_bucket(keyed: bool) -> TokenBucket:
    global _bucket
    rate = RATE_KEYED if keyed else RATE_KEYLESS
    with _bucket_lock:
        if _bucket is None or _bucket.rate != rate:
            _bucket = TokenBucket(rate)
        return _bucket


def _api_key() -> Optional[str]:
    try:
        from okuro.keyring import KeyringStorage

        return KeyringStorage().get_key(KEY_NAME) or None
    except Exception as exc:  # noqa: BLE001 — keyless is the normal case
        log.debug("openalex: no api key (%s)", type(exc).__name__)
        return None


def _mailto() -> Optional[str]:
    try:
        from okuro.yu.conventions import get_convention

        v = get_convention("library.openalex_mailto", None)
    except Exception:  # noqa: BLE001
        return None
    s = str(v or "").strip()
    return s or None


@dataclass
class Usage:
    """What a series of calls cost — summed from x-ratelimit-credits-used."""
    calls: int = 0
    credits: int = 0
    remaining: Optional[int] = None
    limit: Optional[int] = None
    errors: list[str] = field(default_factory=list)

    def note(self, res: HttpResult, fallback_credits: int) -> None:
        self.calls += 1
        h = res.headers or {}
        try:
            self.credits += int(h.get("x-ratelimit-credits-used", fallback_credits))
        except (TypeError, ValueError):
            self.credits += fallback_credits
        for attr, name in (("remaining", "x-ratelimit-remaining"), ("limit", "x-ratelimit-limit")):
            try:
                if h.get(name) is not None:
                    setattr(self, attr, int(h[name]))
            except (TypeError, ValueError):
                pass

    def as_dict(self) -> dict:
        return {"http_calls": self.calls, "credits": self.credits, "budget_remaining": self.remaining,
                "budget_limit": self.limit, "errors": list(self.errors)}


def http_get(url: str, params: Optional[dict] = None, headers: Optional[dict] = None,
             **kw) -> HttpResult:
    """The one network call of this module — tests patch it."""
    kw.setdefault("spacing", 0.0)  # the token bucket paces OpenAlex, not the per-host spacing
    kw.setdefault("timeout", TIMEOUT_S)
    return base.http_get(url, params, headers, **kw)


def _sleep(s: float) -> None:  # patched in tests
    time.sleep(s)


def get_json(path: str, params: dict, *, usage: Optional[Usage] = None,
             credits: int = CREDITS_FILTER) -> dict:
    """GET {API}{path} with the bucket, auth, retries on 429/5xx/network
    errors (Retry-After honoured up to 30 s, else 1 s · 2 s · 4 s). A 429
    with no credits left raises BudgetExhausted at once; other failures
    raise FetchError after RETRIES attempts."""
    key = _api_key()
    params = dict(params)
    mail = _mailto()
    if mail:
        params["mailto"] = mail
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    bucket = _get_bucket(bool(key))
    last = ""
    for attempt in range(RETRIES):
        bucket.take()
        try:
            res = http_get(f"{API}{path}", params, headers)
        except FetchError:
            raise
        except Exception as exc:  # noqa: BLE001 — network: retry
            last = f"{type(exc).__name__}: {str(exc)[:120]}"
            _sleep(2 ** attempt)
            continue
        if usage is not None:
            usage.note(res, credits if res.status == 200 else 0)
        if res.status == 200:
            try:
                return res.json()
            except ValueError as exc:
                raise FetchError(f"openalex {path}: answer was not JSON") from exc
        h = res.headers or {}
        if res.status == 429 and str(h.get("x-ratelimit-remaining", "")).strip() == "0":
            raise BudgetExhausted("openalex: today's credit budget is spent "
                                  f"(resets in {h.get('x-ratelimit-reset', '?')} s) — set the keyring "
                                  f"entry {KEY_NAME} for a 10× budget")
        if res.status in (429, 500, 502, 503, 504):
            last = f"HTTP {res.status}"
            try:
                wait = min(30.0, float(h.get("retry-after")))
            except (TypeError, ValueError):
                wait = float(2 ** attempt)
            _sleep(wait)
            continue
        detail = res.text[:200].replace("\n", " ")
        raise FetchError(f"openalex {path}: HTTP {res.status} {detail}")
    raise FetchError(f"openalex {path}: gave up after {RETRIES} attempts ({last})")


# --- identifiers -------------------------------------------------------------------

_DOI_PREFIX = re.compile(r"^(https?://(dx\.)?doi\.org/|doi:)", re.I)
_ARXIV_VERSION = re.compile(r"v\d+$")
_ARXIV_URL = re.compile(r"arxiv\.org/(?:abs|pdf)/([^\s?#]+?)(?:\.pdf)?(?:v\d+)?$", re.I)


def norm_doi(doi: Optional[str]) -> Optional[str]:
    """``https://doi.org/10.X/Y`` / ``doi:10.X/Y`` / ``10.X/Y`` → ``10.x/y``."""
    s = _DOI_PREFIX.sub("", str(doi or "").strip()).strip().lower()
    return s if s.startswith("10.") else None


def arxiv_doi(arxiv_id: Optional[str]) -> Optional[str]:
    """arXiv id (``2507.23334v2``, ``hep-th/9901001``) → ``10.48550/arxiv.2507.23334``."""
    s = _ARXIV_VERSION.sub("", str(arxiv_id or "").strip())
    return f"10.48550/arxiv.{s.lower()}" if s else None


def work_keys(work: dict) -> set[str]:
    """Every DOI a work answers to: its own, each location's, and the arXiv
    DOI of an arXiv location (``doi:<lower>``)."""
    out: set[str] = set()
    d = norm_doi(work.get("doi"))
    if d:
        out.add(d)
    for loc in work.get("locations") or []:
        d = norm_doi(loc.get("doi"))
        if d:
            out.add(d)
        for u in (loc.get("landing_page_url"), loc.get("pdf_url")):
            m = _ARXIV_URL.search(str(u or ""))
            if m:
                out.add(arxiv_doi(m.group(1)) or "")
        lid = str(loc.get("id") or "")
        if lid.lower().startswith("pmh:oai:arxiv.org:"):
            out.add(arxiv_doi(lid.split(":", 3)[-1]) or "")
    out.discard("")
    return out


def abstract_text(inv: Optional[dict]) -> str:
    """OpenAlex abstract_inverted_index {word: [positions]} → plain text."""
    if not isinstance(inv, dict) or not inv:
        return ""
    pos: dict[int, str] = {}
    for word, places in inv.items():
        for p in places or []:
            if isinstance(p, int):
                pos[p] = word
    return " ".join(pos[i] for i in sorted(pos))


# --- calls -------------------------------------------------------------------------

def _chunks(items: list, n: int) -> Iterable[list]:
    for i in range(0, len(items), n):
        yield items[i:i + n]


def lookup_dois(dois: Iterable[str], *, usage: Optional[Usage] = None) -> dict[str, dict]:
    """``{doi (lower): work}`` for every DOI OpenAlex knows — ceil(n/BATCH)
    filter calls, 1 credit each. A DOI matched through a location maps to
    that work too."""
    wanted = list(dict.fromkeys(d for d in (norm_doi(x) for x in dois) if d))
    out: dict[str, dict] = {}
    for chunk in _chunks(wanted, BATCH):
        # the doi filter splits on "|" and ","; a DOI carrying either cannot be batched
        safe = [d for d in chunk if "|" not in d and "," not in d]
        if not safe:
            continue
        data = get_json("/works", {"filter": "doi:" + "|".join(safe), "select": SELECT_QUALITY,
                                   "per_page": 100}, usage=usage, credits=CREDITS_FILTER)
        want = set(safe)
        for w in data.get("results") or []:
            for k in work_keys(w) & want:
                out.setdefault(k, w)
    return out


def search_title(title: str, *, usage: Optional[Usage] = None, per_page: int = 5) -> list[dict]:
    """Works whose title matches ``title`` (title.search, 10 credits)."""
    t = " ".join(re.sub(r'["|,]', " ", title or "").split())[:200]
    if not t:
        return []
    data = get_json("/works", {"filter": f"title.search:{t}", "select": SELECT_QUALITY,
                               "per_page": per_page}, usage=usage, credits=CREDITS_SEARCH)
    return list(data.get("results") or [])


#: work types and venue types the openalex connector asks for, and the
#: licences it accepts server-side (best_oa_location.license ids, measured)
SEARCH_TYPES = ("article", "book", "book-chapter", "review", "conference-paper")
SEARCH_VENUES = ("journal", "conference", "ebook platform", "book series")
SEARCH_LICENCES = ("cc-by", "cc-by-sa", "cc-by-nc", "cc-by-nc-sa", "cc-by-nd", "cc-by-nc-nd", "public-domain")


def search_works(query: str, *, per_page: int = 10, from_year: Optional[int] = None,
                 usage: Optional[Usage] = None) -> list[dict]:
    """Open-access, open-licence, non-retracted works from reviewed venues
    matching ``query`` (OpenAlex search syntax), best match first. 10 credits."""
    filt = ["is_oa:true", "is_retracted:false", "type:" + "|".join(SEARCH_TYPES),
            "primary_location.source.type:" + "|".join(SEARCH_VENUES),
            "best_oa_location.license:" + "|".join(SEARCH_LICENCES)]
    if from_year:
        filt.append(f"publication_year:>{int(from_year) - 1}")
    data = get_json("/works", {"search": query, "filter": ",".join(filt), "select": SELECT_SEARCH,
                               "per_page": max(1, min(int(per_page), 100))},
                    usage=usage, credits=CREDITS_SEARCH)
    return list(data.get("results") or [])


def _reset_for_tests() -> None:
    global _bucket
    _bucket = None


__all__ = ["API", "BATCH", "TokenBucket", "BudgetExhausted", "Usage", "get_json", "lookup_dois",
           "search_title", "search_works", "work_keys", "norm_doi", "arxiv_doi", "abstract_text",
           "CREDITS_FILTER", "CREDITS_SEARCH", "KEYLESS_DAILY_CREDITS", "KEY_NAME"]
