# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Validation probes — one cheap authenticated HTTP call per catalog
#   entry, timeout-bounded, injectable for tests. Never logs, returns or
#   persists a key value; results are cached with a timestamp.
# index:
#   imports
#   constants
#   class ProbeResult
#   def _default_http
#   def _headers
#   def run_probe
#   class ProbeCache
#   def default_cache
#   def probe_key
# AGENT_HEADER_END -->
"""Validation probes for catalog keys.

A probe is declared in ``catalog.yaml`` (method, https URL, how the key is
sent). The key goes in a HEADER only — never the URL — so no request log line
(httpx logs URLs at INFO) can carry it. Outcomes:

    valid        2xx
    invalid      401 / 403 — the service rejected the key
    error        anything else: rate limit, 5xx, timeout, network failure
    unsupported  the entry declares no probe
    missing      no value stored under any of the entry's names

``detail`` is a fixed phrase built from the status code or the exception
CLASS name — never ``str(exc)`` (a transport error message can echo request
data) and never a response body.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from .catalog import Catalog, KeyEntry, get_catalog
from .resolver import KeyStore, resolve_with_source

DEFAULT_TIMEOUT = 8.0

# (method, url, *, headers, params, json, timeout) -> HTTP status code
HttpFn = Callable[..., int]


@dataclass(frozen=True)
class ProbeResult:
    status: str
    detail: str
    tested_at: float
    http_status: Optional[int] = None
    source: Optional[str] = None  # keyring NAME that was tested, never the value

    def public(self) -> dict[str, Any]:
        return asdict(self)


def _default_http(method: str, url: str, *, headers: dict, params: dict,
                  json: Optional[dict], timeout: float) -> int:
    import httpx

    with httpx.Client(timeout=timeout, follow_redirects=False) as client:
        resp = client.request(method, url, headers=headers, params=params or None, json=json)
        return resp.status_code


def _headers(e: KeyEntry, value: str) -> dict[str, str]:
    p = e.probe
    assert p is not None
    if p.auth == "bearer":
        return {"Authorization": f"Bearer {value}"}
    if p.auth == "token":
        return {"Authorization": f"Token {value}"}
    return {p.header or "": value}


def run_probe(
    e: KeyEntry,
    value: str,
    *,
    http: Optional[HttpFn] = None,
    timeout: float = DEFAULT_TIMEOUT,
    now: Optional[Callable[[], float]] = None,
) -> ProbeResult:
    """Probe one key value against its service. Never raises."""
    clock = now or time.time
    if e.probe is None:
        return ProbeResult("unsupported", "no validation probe for this key", clock())
    call = http or _default_http
    p = e.probe
    try:
        code = int(call(p.method, p.url, headers={"User-Agent": "okuro-keys", **_headers(e, value)},
                        params=dict(p.params), json=p.json, timeout=timeout))
    except Exception as exc:  # noqa: BLE001 — every failure is a result, not a crash
        name = type(exc).__name__
        if "Timeout" in name:
            return ProbeResult("error", f"timed out after {timeout:g}s", clock())
        return ProbeResult("error", f"network error ({name})", clock())

    if 200 <= code < 300:
        status, detail = "valid", f"HTTP {code} — key accepted"
    elif code in (401, 403):
        status, detail = "invalid", f"HTTP {code} — key rejected"
    elif code == 429:
        status, detail = "error", "HTTP 429 — rate limited, try again later"
    else:
        status, detail = "error", f"HTTP {code} — unexpected response"
    return ProbeResult(status, detail, clock(), http_status=code)


class ProbeCache:
    """Last probe result per entry id — a small JSON file, no key material."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()

    def _read(self) -> dict[str, dict]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _write(self, data: dict[str, dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".probe-cache.", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2, sort_keys=True)
            os.replace(tmp, self.path)
        except Exception:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass
            raise

    def all(self) -> dict[str, dict]:
        with self._lock:
            return self._read()

    def get(self, entry_id: str) -> Optional[dict]:
        return self.all().get(entry_id)

    def put(self, entry_id: str, result: ProbeResult) -> None:
        with self._lock:
            data = self._read()
            data[entry_id] = result.public()
            self._write(data)

    def clear(self, entry_id: str) -> None:
        with self._lock:
            data = self._read()
            if data.pop(entry_id, None) is not None:
                self._write(data)


def default_cache() -> ProbeCache:
    from okuro.db.engine import okuro_home

    return ProbeCache(okuro_home() / "keys" / "probe-cache.json")


def probe_key(
    entry_id: str,
    storage: Optional[KeyStore] = None,
    *,
    http: Optional[HttpFn] = None,
    cache: Optional[ProbeCache] = None,
    catalog: Optional[Catalog] = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> ProbeResult:
    """Resolve an entry's stored key, probe it, cache the outcome."""
    cat = catalog or get_catalog()
    e = cat.get(entry_id)
    if e is None:
        raise KeyError(f"unknown key catalog entry: {entry_id!r}")
    if e.probe is None:
        return ProbeResult("unsupported", "no validation probe for this key", time.time())
    r = resolve_with_source(entry_id, storage, catalog=cat)
    if r is None:
        return ProbeResult("missing", "no key stored", time.time())
    result = run_probe(e, r.value, http=http, timeout=timeout)
    result = ProbeResult(
        status=result.status,
        detail=result.detail.replace(r.value, "<redacted>") if r.value else result.detail,
        tested_at=result.tested_at,
        http_status=result.http_status,
        source=r.name,
    )
    (cache or default_cache()).put(entry_id, result)
    return result
