# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: web_search — run a query down the provider chain (the user's own
#   keys in key-catalog order, then the bundled SearXNG), with per-provider
#   timeouts, cross-process rate gates, bounded 429 backoff and fall-through
#   on error. Returns normalized results plus what every provider did.
# index:
#   imports
#   constants
#   def validate
#   def _local_inference
#   def _http_call
#   def _run_provider
#   def _build_chain
#   def _no_provider_message
#   def web_search
# AGENT_HEADER_END -->
"""The web-search chain.

Owner decision 2026-09-22: okuro uses the user's own web-search key when one
is set, otherwise the bundled SearXNG, otherwise no web search — and okuro
keeps working either way. The ORDER of the keyed providers is the key
catalog's (``okuro.keys.resolver.resolve_all("web_search")``: Brave → Tavily
→ Exa today), so re-ordering or adding a key type is a catalog edit plus, for
a new API, one adapter in :mod:`okuro.websearch.providers`.

Fall-through: a provider that errors, times out or stays rate-limited after
one bounded backoff hands the query to the next one. A provider that answers
with zero results has ANSWERED — the chain stops there, so one empty query
never spends every paid key the user has.

SearXNG is never installed from here. When it is missing the response says
so and names the two places the user can install it; when it is installed
but stopped it is started on demand (``web_search.searxng.autostart``).

Keys: resolved per call from the keyring, sent only in headers, never logged,
never in an ``Attempt`` — ``detail`` strings are built from status codes and
exception class names, and any stray occurrence of a key is redacted.
"""

from __future__ import annotations

import logging
import re
import time
from functools import lru_cache
from typing import Any, Callable, Optional

from . import providers as P
from .ratelimit import RateGate, backoff_delay, default_gate
from .results import Attempt, SearchResponse

logger = logging.getLogger("okuro.websearch")

MAX_COUNT = 20
DEFAULT_COUNT = 8
MAX_QUERY_CHARS = 400
#: One retry after a 429, then the chain moves on.
MAX_RATE_LIMIT_RETRIES = 1

_LANG = re.compile(r"^[a-z]{2,3}(-[A-Za-z0-9]{2,4})?$")

# (provider, request) -> (status_code, headers, json-or-None)
HttpFn = Callable[[P.Provider, P.Request], tuple[int, dict, Any]]
GateFactory = Callable[[P.Provider], RateGate]
SearxngFn = Callable[[], tuple[Optional[str], str, str]]


def validate(query: str, count: Any, freshness: Optional[str], language: Optional[str],
             provider: Optional[str]) -> tuple[P.Query, str]:
    """Normalise arguments or raise ValueError with the reason."""
    text = " ".join(str(query or "").split())
    if not text:
        raise ValueError("query is empty")
    if len(text) > MAX_QUERY_CHARS:
        raise ValueError(f"query is longer than {MAX_QUERY_CHARS} characters")
    try:
        n = int(count if count is not None else DEFAULT_COUNT)
    except (TypeError, ValueError):
        raise ValueError("count must be an integer") from None
    n = max(1, min(MAX_COUNT, n))
    fresh = (freshness or "").strip().lower() or None
    if fresh is not None and fresh not in P.FRESHNESS:
        raise ValueError(f"freshness must be one of {', '.join(P.FRESHNESS)}")
    lang = (language or "").strip() or None
    if lang is not None:
        head, _, tail = lang.partition("-")
        lang = head.lower() + (f"-{tail}" if tail else "")
        if not _LANG.match(lang):
            raise ValueError("language must be an ISO 639-1 code such as 'en' or 'de-CH'")
    prov = (provider or "auto").strip().lower()
    if prov not in ("auto", *P.PROVIDER_NAMES):
        raise ValueError(f"provider must be auto or one of {', '.join(P.PROVIDER_NAMES)}")
    return P.Query(text=text, count=n, freshness=fresh, language=lang), prov


@lru_cache(maxsize=1)
def _local_inference() -> bool:
    """Whether this edition runs local models (probed once per process)."""
    try:
        from okuro.ai_models.edition import local_inference_enabled
        from okuro.capability import capabilities

        return bool(local_inference_enabled(capabilities()))
    except Exception:  # noqa: BLE001
        return False


def _http_call(provider: P.Provider, req: P.Request) -> tuple[int, dict, Any]:
    """The real transport. Loopback SearXNG ignores proxy env vars."""
    import httpx

    with httpx.Client(timeout=provider.timeout, follow_redirects=False,
                      trust_env=provider.entry_id is not None) as client:
        resp = client.request(req.method, req.url, headers={"User-Agent": "okuro-websearch", **req.headers},
                              params=req.params or None, json=req.json)
        payload: Any = None
        if 200 <= resp.status_code < 300:
            try:
                payload = resp.json()
            except ValueError:
                payload = None
        return resp.status_code, dict(resp.headers), payload


def _redact(text: str, key: Optional[str]) -> str:
    return text.replace(key, "<redacted>") if key else text


def _run_provider(
    provider: P.Provider,
    q: P.Query,
    key: Optional[str],
    *,
    http: HttpFn,
    gate: Optional[RateGate],
    sleep: Callable[[float], None],
) -> tuple[list, Attempt]:
    """One provider, with its rate gate and bounded 429 retry. Never raises."""
    started = time.monotonic()

    def done(status: str, detail: str = "") -> Attempt:
        return Attempt(provider=provider.name, status=status, detail=_redact(detail, key),
                       elapsed_ms=int((time.monotonic() - started) * 1000))

    req = provider.request(q, key)
    for attempt in range(1, MAX_RATE_LIMIT_RETRIES + 2):
        if gate is not None:
            gate.wait()
        try:
            code, headers, payload = http(provider, req)
        except Exception as exc:  # noqa: BLE001 — every failure is an attempt
            name = type(exc).__name__
            if "Timeout" in name:
                return [], done("error", f"timed out after {provider.timeout:g}s")
            return [], done("error", f"network error ({name})")

        if code == 429:
            retry_after = {k.lower(): v for k, v in (headers or {}).items()}.get("retry-after")
            if attempt > MAX_RATE_LIMIT_RETRIES:
                return [], done("rate_limited", "HTTP 429 — rate limited, moved on")
            delay = backoff_delay(attempt, retry_after)
            if gate is not None:
                gate.penalise(delay)
            else:
                sleep(delay)
            continue
        if code in (401, 403):
            return [], done("error", f"HTTP {code} — key rejected")
        if not 200 <= code < 300:
            return [], done("error", f"HTTP {code}")
        if payload is None:
            return [], done("error", "response was not JSON")
        try:
            rows = provider.parse(payload, q)
        except P.ProviderError as exc:
            return [], done(exc.status, exc.detail)
        except Exception as exc:  # noqa: BLE001
            return [], done("error", f"unreadable response ({type(exc).__name__})")
        rows = rows[: q.count]
        return rows, done("ok" if rows else "empty", f"{len(rows)} result(s)")
    return [], done("rate_limited", "HTTP 429 — rate limited")  # pragma: no cover


def _default_searxng() -> tuple[Optional[str], str, str]:
    from . import searxng

    return searxng.ensure_running()


def _build_chain(prov: str, storage) -> tuple[list[tuple[P.Provider, Optional[str]]], list[Attempt], bool]:
    """``([(provider, key)], pre-attempts, include_searxng)`` for one call."""
    from okuro.keys.resolver import resolve_all, resolve_with_source

    attempts: list[Attempt] = []
    chain: list[tuple[P.Provider, Optional[str]]] = []
    if prov == "searxng":
        return chain, attempts, True
    if prov == "auto":
        for r in resolve_all("web_search", storage):
            adapter = P.BY_ENTRY.get(r.entry_id)
            if adapter is None:
                attempts.append(Attempt(provider=r.entry_id, status="error",
                                        detail="catalog key has no okuro search adapter"))
                continue
            chain.append((adapter, r.value))
        return chain, attempts, True
    adapter = next(a for a in P.BY_ENTRY.values() if a.name == prov)
    r = resolve_with_source(adapter.entry_id, storage)
    if r is None:
        attempts.append(Attempt(provider=adapter.name, status="no_key",
                                detail=f"no {adapter.label} key in the keyring"))
    else:
        chain.append((adapter, r.value))
    return chain, attempts, False


def _no_provider_message(attempts: list[Attempt], local_inference: bool) -> str:
    tried = [a for a in attempts if a.status not in ("no_key",)]
    parts = ["No web search provider answered." if tried else "No web search provider is available."]
    parts.append("Options: (1) add a Brave, Tavily or Exa key in Settings › Keys › Web search;")
    sx = next((a for a in attempts if a.provider == "searxng"), None)
    if sx is None or sx.status == "not_installed":
        parts.append(
            "(2) install the bundled SearXNG (no key needed): Settings › Keys › "
            "Bundled SearXNG → Install, or run `okuro service searxng install`."
            " okuro did not install anything."
        )
    elif sx.status == "not_running":
        parts.append("(2) start the bundled SearXNG: Settings › Keys, or `okuro service searxng start`.")
    if not local_inference:
        parts.append("This edition runs no local models; cloud agents usually bring their own web search.")
    return " ".join(parts)


def web_search(
    query: str,
    count: Any = DEFAULT_COUNT,
    freshness: Optional[str] = None,
    language: Optional[str] = None,
    provider: Optional[str] = "auto",
    *,
    storage=None,
    http: Optional[HttpFn] = None,
    gate_factory: Optional[GateFactory] = None,
    searxng: Optional[SearxngFn] = None,
    local_inference: Optional[bool] = None,
    sleep: Callable[[float], None] = time.sleep,
) -> SearchResponse:
    """Search the web through okuro's provider chain.

    ``provider`` = ``auto`` (keys in catalog order, then SearXNG) or one
    provider name to force it. Raises ValueError on bad arguments; every
    runtime failure is reported in the response instead.
    """
    q, prov = validate(query, count, freshness, language, provider)
    call = http or _http_call
    gates = gate_factory or (lambda p: default_gate(p.name, p.min_interval))
    chain, attempts, with_searxng = _build_chain(prov, storage)

    resp = SearchResponse(query=q.text, provider=None, attempts=attempts,
                          filters={"count": q.count, "freshness": q.freshness, "language": q.language})

    def finish(p: P.Provider, rows: list) -> SearchResponse:
        resp.provider = p.name
        resp.results = rows
        ignored = [k for k, supported in (("language", p.supports_language),
                                          ("freshness", p.supports_freshness))
                   if getattr(q, k) and not supported]
        if ignored:
            resp.filters["ignored"] = ignored
        logger.info("web_search provider=%s results=%d", p.name, len(rows))
        return resp

    for adapter, key in chain:
        gate = gates(adapter) if adapter.min_interval > 0 else None
        rows, attempt = _run_provider(adapter, q, key, http=call, gate=gate, sleep=sleep)
        attempts.append(attempt)
        logger.info("web_search attempt provider=%s status=%s ms=%d",
                    attempt.provider, attempt.status, attempt.elapsed_ms)
        if attempt.status in ("ok", "empty"):
            return finish(adapter, rows)

    if with_searxng:
        started = time.monotonic()
        url, state, detail = (searxng or _default_searxng)()
        if url is None:
            attempts.append(Attempt(provider="searxng", status=state, detail=detail,
                                    elapsed_ms=int((time.monotonic() - started) * 1000)))
        else:
            sx = P.SearxngProvider(url)
            rows, attempt = _run_provider(sx, q, None, http=call, gate=None, sleep=sleep)
            if detail and attempt.status in ("ok", "empty"):
                attempt = Attempt(attempt.provider, attempt.status,
                                  f"{attempt.detail}; {detail}", attempt.elapsed_ms)
            attempts.append(attempt)
            if attempt.status in ("ok", "empty"):
                return finish(sx, rows)

    if prov not in ("auto", "searxng"):
        last = attempts[-1] if attempts else None
        resp.message = (
            f"{prov} did not answer ({last.status}: {last.detail})." if last else f"{prov} did not answer."
        ) + " Use provider=auto to fall through to the other providers."
        return resp
    li = _local_inference() if local_inference is None else local_inference
    resp.message = _no_provider_message(attempts, li)
    return resp
