# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The library-discover connector registry — name → module with
#   search(intent, *, limit) / fetch(candidate), its kinds, enabled flag and
#   a one-line note for the UI.
# index: ORDER | def get | def all_connectors | def describe
# AGENT_HEADER_END -->
"""Connectors, one module per open-licence source. No shadow libraries, ever."""

from __future__ import annotations

import importlib
from types import ModuleType

#: every connector, in the order a run asks them
ORDER = ("doab", "oapen", "arxiv", "openstax", "otl", "rfc", "openalex")


def get(name: str) -> ModuleType:
    if name not in ORDER:
        raise KeyError(f"unknown source '{name}' — one of {', '.join(ORDER)}")
    return importlib.import_module(f"okuro.library.discover.connectors.{name}")


def all_connectors() -> list[ModuleType]:
    return [get(n) for n in ORDER]


def describe() -> list[dict]:
    """[{name, enabled, kinds, note}] — GET /api/library/discover/sources."""
    return [{"name": m.NAME, "enabled": bool(m.ENABLED), "kinds": list(m.KINDS), "note": m.NOTE}
            for m in all_connectors()]


__all__ = ["ORDER", "get", "all_connectors", "describe"]
