# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The measurement registry — one entry per pre-registered measurement:
#   its question, the artifact that registered it (pinned by content hash),
#   the report its evidence hangs under, a runner, and a live blocker check.
# index: Outcome | RunContext | Measurement | REGISTRY | get | all_measurements
# AGENT_HEADER_END -->
"""Measurements as code.

THE CLASS THIS CLOSES. Measured 2026-09-21 (audit report e95ab8eb): five
instruments were built and their measurements never ran. Each one's
instrument was a function; its RUN — the inputs, the decision rule, the
trigger and where the result goes — lived in a reminder, an artifact or a
code comment, and had to be reassembled by hand every time. So nobody ran
them. A reminder is a request to a human to rebuild a run; this registry is
the run.

ONE ENTRY = ONE COMMAND. ``okuro measure run <id>`` refuses when the
pre-registration artifact changed after it was pinned, reports a blocked
measurement with its exact reason instead of skipping it, and otherwise writes
ONE evidence artifact under the entry's report. A run without an evidence row
did not happen — ``okuro measure status`` and the doctor probe read nothing
else.

Entries are added in ``definitions.py``; this module only defines the shape so
the runner, the CLI and the doctor probe share it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Optional


@dataclass
class Outcome:
    """What one run found.

    ``verdict`` is the one line a status table shows. ``body`` is the raw,
    reproducible output a reader can check against the verdict. ``data`` is
    the same result as JSON, appended to the evidence so a later run can be
    compared without re-parsing prose.
    """

    verdict: str
    summary: str
    body: str
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class RunContext:
    """Inputs one run may use. ``options`` carries CLI ``--opt k=v`` pairs."""

    now: datetime
    dry_run: bool = False
    options: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Measurement:
    """One pre-registered measurement.

    ``prereg_sha256`` pins the pre-registration body as it was when the entry
    was written; the runner refuses on any other hash, because a method edited
    after results were seen is not the method that was registered.

    ``blocked_by`` returns every reason the measurement cannot run NOW, each
    precise enough to act on, or ``[]``. It is evaluated live on every run and
    every status read, so a measurement unblocks by itself when its
    precondition lands — never by someone remembering to flip a flag.

    ``cadence_days`` makes a measurement recurring: ``run-due`` runs it when
    its newest evidence is older than that, and the doctor probe calls it
    overdue. ``None`` means run on demand; the probe then only asks that it has
    run at least once.
    """

    id: str
    title: str
    question: str
    prereg_artifact_id: str
    prereg_sha256: str
    report_id: str
    run: Callable[[RunContext], Outcome]
    blocked_by: Callable[[], list[str]] = field(default=lambda: [])
    cadence_days: Optional[int] = None
    writes: str = "evidence artifact only"


_REGISTRY: dict[str, Measurement] = {}


def register(m: Measurement) -> Measurement:
    if m.id in _REGISTRY:
        raise ValueError(f"measurement {m.id!r} registered twice")
    _REGISTRY[m.id] = m
    return m


def _ensure_loaded() -> None:
    if not _REGISTRY:
        from okuro.measure import definitions  # noqa: F401 — registers on import


def all_measurements() -> list[Measurement]:
    _ensure_loaded()
    return list(_REGISTRY.values())


def get(measurement_id: str) -> Measurement:
    _ensure_loaded()
    try:
        return _REGISTRY[measurement_id]
    except KeyError:
        known = ", ".join(sorted(_REGISTRY))
        raise KeyError(f"unknown measurement {measurement_id!r} — known: {known}") from None


__all__ = ["Measurement", "Outcome", "RunContext", "all_measurements", "get", "register"]
