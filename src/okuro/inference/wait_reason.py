# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: THE one machine-readable answer to "is this a GPU WAIT (ask again
#          later, a queue state) or a FAILURE?" (slotline step 2b). Decided by
#          the exception's TYPE, an explicit ``wait_reason`` it carries, or the
#          ``reason`` field of a runtime door's 503 JSON — never by English
#          text. Replaces the four text classifiers that disagreed (p0
#          S4-02/S4-04: make.gpu_wait_of's words, jobs/kinds._GPU_WAIT_LOG,
#          make_batch.is_gpu_wait, studio_flow.is_gpu_wait); a real timeout
#          of the work itself is never a wait.
# index: reason codes (GPU_WAIT GPU_SKIPPED GPU_BUSY GPU_WRITING | NEVER_FITS
#        START_FAILED TIMEOUT RUNTIME_DOWN OWNER_DOWN) | WAITS | is_wait | reason_of |
#        DoorRefused (a door's 503 as an exception) | door_reason (a door's
#        503 body -> its reason) | EXIT_WAIT (the process-boundary form)
# AGENT_HEADER_END -->
"""Wait or fail — one reason code.

A GPU WAIT is a queue state: nothing ran, the job asks again when room may
exist. Everything else is a failure with a reason. Codes:

=================  =====  ==================================================
code               wait?  meaning
=================  =====  ==================================================
``gpu_wait``       yes    no GPU room now (the broker / a door could not book it)
``gpu_skipped``    yes    the night rule skipped a background start (P5)
``gpu_busy``       yes    handed back: its runtime is busy, another card is free
``gpu_writing``    yes    its own list run's WRITING holds it (the writing guard,
                          owner rule 2026-11-20): it does not fit beside the models
                          the run writes with and waits until every prompt is written
``never_fits``     no     a verdict: larger than the EMPTY card(s)
``start_failed``   no     its runtime did not start (or backs off after failing)
``runtime_down``   no     its runtime is not there and okuro cannot start it
``owner_down``     no     okuro-gpu itself does not answer
``timeout``        no     the WORK ran out of time (a budget, a queue bound, a read)
=================  =====  ==================================================

Across a process boundary (a job unit wrapped in ``okuro gpu run``) the wait
is the exit code :data:`EXIT_WAIT` (75, EX_TEMPFAIL) — never a word in a log.
"""

from __future__ import annotations

import json
from typing import Iterator, Optional

GPU_WAIT = "gpu_wait"
GPU_SKIPPED = "gpu_skipped"
GPU_BUSY = "gpu_busy"
#: the writing guard's wait (F1, owner 2026-11-23): set by the GPU owner on the
#: queue row of a load that only the run's own writing keeps out
#: (Broker._round), read by the run's slice loop through
#: writing_guard.held_works — such a row never keeps the next slice waiting
GPU_WRITING = "gpu_writing"
NEVER_FITS = "never_fits"
START_FAILED = "start_failed"
RUNTIME_DOWN = "runtime_down"
OWNER_DOWN = "owner_down"
TIMEOUT = "timeout"

#: the codes that are a wait (a queue state), never a failure
WAITS = frozenset({GPU_WAIT, GPU_SKIPPED, GPU_BUSY, GPU_WRITING})
#: every code okuro knows; a door body naming another is read as unknown
CODES = WAITS | {NEVER_FITS, START_FAILED, RUNTIME_DOWN, OWNER_DOWN, TIMEOUT}

#: a job unit that ended on a GPU wait exits with this (EX_TEMPFAIL); the
#: ``gpu`` job kind re-queues it (okuro gpu run passes a child's code through)
EXIT_WAIT = 75

#: a door 503 ``kind`` (runtime_door) that is a failed START, not "no room"
START_KINDS = ("start_failed", "backing_off")


def is_wait(reason: Optional[str]) -> bool:
    """True only for a wait code (:data:`WAITS`)."""
    return reason in WAITS


class DoorRefused(RuntimeError):
    """A runtime door's 503 (okuro JSON) for a caller that is not ComfyUI's
    adapter (runtime_http): ``wait_reason`` is the door's own reason."""

    def __init__(self, message: str, *, wait_reason: str, explain: Optional[dict] = None,
                 skipped: bool = False, kind: Optional[str] = None,
                 retry_after_s: Optional[float] = None):
        super().__init__(message)
        self.wait_reason = wait_reason
        self.explain = explain or {}
        self.skipped = bool(skipped)
        self.kind = kind
        self.retry_after_s = retry_after_s


def door_reason(body: dict) -> str:
    """The reason of a door's 503 body: its ``reason`` when it names a known
    code (a door on this code), else read from its ``kind`` (a door from
    before step 2b: start kinds = ``start_failed``, ``skipped`` =
    ``gpu_skipped``, anything else = ``gpu_wait`` — what such a door meant)."""
    reason = body.get("reason")
    if reason in CODES:
        return str(reason)
    kind = body.get("kind")
    if kind in START_KINDS:
        return START_FAILED
    if kind == "skipped" or body.get("skipped"):
        return GPU_SKIPPED
    return GPU_WAIT


def door_body(raw: bytes) -> Optional[dict]:
    """A response body that is a runtime door's own JSON (``door: okuro``),
    else None."""
    try:
        body = json.loads((raw or b"{}").decode("utf-8", "replace") or "{}")
    except ValueError:
        return None
    return body if isinstance(body, dict) and body.get("door") == "okuro" else None


def _chain(exc: Optional[BaseException]) -> Iterator[BaseException]:
    seen: set = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        yield exc
        exc = exc.__cause__ or exc.__context__


def _typed(e: BaseException) -> Optional[str]:
    """The reason one exception's TYPE says, or None (no opinion)."""
    from okuro.inference.broker import BrokerNeverFits, BrokerRejection, BrokerSkipped
    from okuro.inference.lease_client import (LeaseError, LeaseNeverFits, LeaseSkipped,
                                              OwnerUnavailable)
    from okuro.inference.runtimes import RuntimeStartFailed, RuntimeUnavailable

    if isinstance(e, (BrokerNeverFits, LeaseNeverFits)):
        return NEVER_FITS
    if isinstance(e, (BrokerSkipped, LeaseSkipped)):
        return GPU_SKIPPED
    if isinstance(e, BrokerRejection):
        return GPU_WAIT
    if isinstance(e, OwnerUnavailable):
        return OWNER_DOWN
    if isinstance(e, LeaseError):
        return GPU_WAIT
    if isinstance(e, RuntimeStartFailed):
        return START_FAILED
    if isinstance(e, RuntimeUnavailable):
        if getattr(e, "skipped", False):
            return GPU_SKIPPED
        # the broker's refusal re-raised as RuntimeUnavailable keeps its
        # reason (runtimes._unavailable, ``from`` the BrokerRejection): its
        # cause decides — a never-fits verdict stays one
        for c in _chain(e.__cause__):
            typed = _typed(c)
            if typed is not None:
                return typed
        if getattr(e, "explain", None):
            return GPU_WAIT
        # not healthy after N s, exited while starting, not okuro's to start:
        # waiting never brings it back (p0 S4-02, measured 2026-11-16 03:46:37)
        return RUNTIME_DOWN
    if isinstance(e, TimeoutError):          # socket.timeout too (Python >= 3.10)
        return TIMEOUT
    return None


def reason_of(exc: Optional[BaseException]) -> Optional[str]:
    """The reason code of ``exc`` — the first exception of its chain (outer
    first) that carries an explicit ``wait_reason`` or whose type says one;
    None when nothing in the chain does (a plain failure). Never reads the
    message text."""
    for e in _chain(exc):
        explicit = getattr(e, "wait_reason", None)
        if isinstance(explicit, str) and explicit in CODES:
            return explicit
        typed = _typed(e)
        if typed is not None:
            return typed
    return None


__all__ = ["CODES", "DoorRefused", "EXIT_WAIT", "GPU_BUSY", "GPU_SKIPPED", "GPU_WAIT",
           "GPU_WRITING", "NEVER_FITS", "OWNER_DOWN", "RUNTIME_DOWN", "START_FAILED",
           "START_KINDS", "TIMEOUT", "WAITS", "door_body", "door_reason", "is_wait", "reason_of"]
