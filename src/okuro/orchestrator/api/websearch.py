# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: /api/websearch — the bundled SearXNG row of Settings › Keys:
#   status (installed / running / pinned commit / licence / footprint),
#   install as a background job, start, stop, and a one-query test.
#   Loopback-only; no keyring session needed (no secret is read or shown).
# index:
#   imports
#   router
#   class _InstallJob
#   def _require_local
#   def _status
#   def searxng_status
#   def searxng_install
#   def searxng_start
#   def searxng_stop
#   def searxng_test
# AGENT_HEADER_END -->
"""``/api/websearch/searxng`` — install and run okuro's bundled SearXNG.

The Keys tab offers the keyless fallback of the web-search chain here:
"not installed → Install", "stopped → Start", and "Test" (one real query
through SearXNG only). Install takes seconds with a warm pip cache and
minutes without, so it runs as a background job the page polls through
``GET`` — the response carries ``job`` = {state, phase, error}.

The install is an explicit user action. Nothing here runs it implicitly,
and ``web_search`` never calls it (it only starts an installed instance).
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

logger = logging.getLogger("okuro.orchestrator.api.websearch")

router = APIRouter(prefix="/api/websearch", tags=["websearch"])


class TestRequest(BaseModel):
    query: str = Field("okuro agent-native OS", min_length=1, max_length=400)


class _InstallJob:
    """One install at a time per process; state is what the page polls."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.state = "idle"  # idle | running | done | failed
        self.phase: Optional[str] = None
        self.error: Optional[str] = None
        self.started_at: Optional[float] = None
        self.finished_at: Optional[float] = None
        self._thread: Optional[threading.Thread] = None

    def public(self) -> dict[str, Any]:
        return {"state": self.state, "phase": self.phase, "error": self.error,
                "started_at": self.started_at, "finished_at": self.finished_at}

    def start(self, target) -> bool:
        with self._lock:
            if self.state == "running":
                return False
            self.state, self.phase, self.error = "running", "Starting", None
            self.started_at, self.finished_at = time.time(), None

            def _run() -> None:
                try:
                    target(progress=self._progress)
                    self.state = "done"
                    self.phase = "Installed"
                except Exception as exc:  # noqa: BLE001 — surfaced to the page
                    logger.exception("SearXNG install failed")
                    self.state = "failed"
                    self.error = f"{type(exc).__name__}: {exc}"
                finally:
                    self.finished_at = time.time()

            self._thread = threading.Thread(target=_run, name="searxng-install", daemon=True)
            self._thread.start()
            return True

    def _progress(self, message: str) -> None:
        self.phase = message

    def join(self, timeout: Optional[float] = None) -> None:  # tests
        if self._thread is not None:
            self._thread.join(timeout)


_job = _InstallJob()


def _require_local(request: Request) -> None:
    from okuro.orchestrator.api.main import _require_loopback

    _require_loopback(request)


def _searxng():
    from okuro.websearch import searxng

    return searxng


def _status() -> dict[str, Any]:
    try:
        out = _searxng().status(detail=True)
    except Exception as exc:  # noqa: BLE001
        logger.exception("searxng status failed")
        raise HTTPException(500, f"SearXNG status failed: {type(exc).__name__}")
    out["job"] = _job.public()
    return out


@router.get("/searxng")
def searxng_status(request: Request) -> dict[str, Any]:
    """Installed / running / pinned commit / licence / footprint + install job."""
    _require_local(request)
    return _status()


@router.post("/searxng/install", status_code=202)
def searxng_install(request: Request) -> dict[str, Any]:
    """Start the install in the background; poll GET for progress."""
    _require_local(request)
    sx = _searxng()
    if not _job.start(lambda progress: sx.install(progress=progress)):
        raise HTTPException(409, "An install is already running")
    return _status()


@router.post("/searxng/start")
def searxng_start(request: Request) -> dict[str, Any]:
    """Start an installed SearXNG and wait (≤20 s) until /healthz answers."""
    _require_local(request)
    url, state, detail = _searxng().ensure_running(autostart=True, wait=20.0)
    if url is None:
        raise HTTPException(409 if state == "not_installed" else 503, detail or state)
    return _status()


@router.post("/searxng/stop")
def searxng_stop(request: Request) -> dict[str, Any]:
    """Stop the service (it stays installed)."""
    _require_local(request)
    sx = _searxng()
    try:
        sx.stop()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(500, f"Stop failed: {exc}")
    return _status()


@router.post("/searxng/test")
def searxng_test(request: Request, body: Optional[TestRequest] = None) -> dict[str, Any]:
    """One real query through SearXNG only (starts it if installed + stopped)."""
    _require_local(request)
    from okuro.websearch import web_search

    query = (body or TestRequest()).query
    resp = web_search(query, count=5, provider="searxng")
    attempt = resp.attempts[-1].public() if resp.attempts else None
    return {
        "ok": resp.ok,
        "query": resp.query,
        "count": len(resp.results),
        "elapsed_ms": attempt["elapsed_ms"] if attempt else None,
        "detail": attempt["detail"] if attempt else None,
        "message": resp.message,
        "results": [r.public() for r in resp.results],
    }
