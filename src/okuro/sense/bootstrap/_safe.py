# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Bootstrap section safety wrapper — log + record failures instead of swallowing them.
# index: imports | FAILED_SECTIONS | schema_drift | degraded | _safe | get_failed_sections | clear_failed_sections |
#   format_degraded_block
# AGENT_HEADER_END -->
"""Bootstrap section safety wrapper.

Audit 2026-04-26 (R1) found ~30 `except Exception: pass` sites in the
bootstrap pipeline. Each silently dropped a section/sub-block from the
packet — DB lookups, profile reads, design-profile resolvers, project
queries — leaving the user with a clean-looking packet that was
actually missing data. Zero degraded-mode signal.

`_safe(name, fn)` calls `fn()` and:
- returns `fn()`'s result on success
- on exception: logs a warning AND records `(name, error)` into a
  module-level list so the assembler can surface the degradation in
  the packet header
- returns a sentinel (default ``None``; callers pass ``default=`` for
  cases where they need a different empty value, e.g. ``""``)

Convention: each call site picks a unique ``name`` (e.g.
``"sections.build_design_profile.project_lookup"``) so a degraded-mode
report can pinpoint which sub-block failed without grepping the source.

The list is process-global, not thread-local — bootstrap runs in a
single request and is not entered concurrently by the same process.
``clear_failed_sections()`` MUST be called at the start of each
``assemble()`` to avoid cross-bootstrap leakage.

A READ OF A COLUMN OR TABLE THE STORE LACKS IS NOT A DEGRADED SECTION, IT IS
SCHEMA DRIFT (class A14, todo 29e1692f). bootstrap read ``projects.design_profile``
for months — a column no migration ever created — and ``_safe`` turned each
"no such column" into a quiet degraded line. The schema check
(okuro.db.schema_check) compares the live store with what the MIGRATIONS define,
so it cannot see code that reads a column no migration creates. So:

- under a test run (``PYTEST_CURRENT_TEST`` set) :func:`degraded` RE-RAISES a
  schema drift: a test that runs the section on a fresh store fails on it;
- live, it is recorded as before and :func:`format_degraded_block` names it as
  schema drift, apart from the ordinary failures.

Every degraded handler of the bootstrap goes through :func:`degraded` (the
``_safe`` wrapper and the sections that catch their own failures).
"""

from __future__ import annotations

import logging
import os
import re
import sqlite3
from typing import Any, Callable, TypeVar

log = logging.getLogger("okuro.sense.bootstrap")

# Global accumulator for the current bootstrap. Reset by
# ``clear_failed_sections()`` at the top of ``assemble()``.
FAILED_SECTIONS: list[tuple[str, str]] = []

T = TypeVar("T")

_DRIFT = re.compile(r"\bno such (column|table)\b", re.I)


def schema_drift(exc: BaseException) -> bool:
    """Is ``exc`` a read of a column or table the store does not have?"""
    return isinstance(exc, sqlite3.OperationalError) and bool(_DRIFT.search(str(exc)))


def _strict() -> bool:
    """A test is running: schema drift fails it instead of degrading a section."""
    return bool(os.environ.get("PYTEST_CURRENT_TEST"))


def degraded(name: str, exc: BaseException) -> None:
    """Record that section ``name`` failed with ``exc`` (log + FAILED_SECTIONS) —
    the one door of every bootstrap degraded handler. Call it inside the
    ``except`` block: under a test run a schema drift is re-raised from here."""
    if schema_drift(exc) and _strict():
        raise exc
    log.warning("bootstrap section %r failed: %s", name, exc)
    FAILED_SECTIONS.append((name, str(exc)))


def _safe(name: str, fn: Callable[[], T], *, default: Any = None) -> T | Any:
    """Run ``fn()`` and capture any exception.

    Args:
        name: Stable identifier for the call site (e.g.
            ``"sections.build_project.db_query"``). Surfaces in the
            log line and in the degraded-mode block.
        fn: Zero-arg callable to invoke. Wrap any args via lambda
            (e.g. ``_safe("...", lambda: build_project(slug))``).
        default: Sentinel returned on exception. ``None`` is correct
            for most builders that already short-circuit on
            ``None``. Pass ``""`` when the caller appends to a string,
            ``[]`` when it iterates, etc.

    Returns:
        ``fn()`` on success, ``default`` on exception.
    """
    try:
        return fn()
    except Exception as exc:
        degraded(name, exc)
        return default


def get_failed_sections() -> list[tuple[str, str]]:
    """Return a copy of the failure list for the current bootstrap."""
    return list(FAILED_SECTIONS)


def clear_failed_sections() -> None:
    """Reset the failure list. Called at the top of ``assemble()``
    so consecutive bootstraps don't accumulate cross-run failures."""
    FAILED_SECTIONS.clear()


def format_degraded_block(failures: list[tuple[str, str]]) -> str:
    """Render the degraded-mode summary block for the packet.

    Inserted by the assembler AFTER the banner directive but BEFORE the
    rest of the packet, so the user can't miss it. Keeps the banner UX
    intact while making degradation impossible to overlook.
    """
    if not failures:
        return ""
    lines = [
        "## ⚠ Bootstrap degraded",
        "The following sections failed to load and are missing from this packet:",
    ]
    drift = [(n, e) for n, e in failures if e and _DRIFT.search(e)]
    for name, err in failures:
        if (name, err) in drift:
            continue
        # Keep the rendered error short — full traceback is in the log.
        err_short = err.splitlines()[0][:200] if err else "<no message>"
        lines.append(f"  - {name}: {err_short}")
    if drift:
        # schema drift apart: the code reads a column or table this store does not have — a migration
        # not applied (the System section's schema line names it) or one no migration creates
        lines.append("  Schema drift — the code reads what this store does not have:")
        lines.extend(f"  - {name}: {err.splitlines()[0][:200]}" for name, err in drift)
        lines.append("  `okuro migrate --check-schema` says whether a migration is pending; if none is, "
                     "the code reads a column no migration creates.")
    lines.append("Run `okuro doctor` for the full picture.")
    return "\n".join(lines)
