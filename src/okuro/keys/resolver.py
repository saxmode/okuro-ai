# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Resolve catalog keys from the keyring (canonical, then aliases),
#   resolve a category in chain order, and report per-entry status. Status
#   NEVER carries a key value — only names, presence and test results.
# index:
#   imports
#   class Resolution
#   def default_storage
#   def resolve_with_source
#   def resolve
#   def resolve_category
#   def resolve_all
#   def present_names
#   def status
# AGENT_HEADER_END -->
"""Catalog-driven key resolution over :class:`okuro.keyring.KeyringStorage`.

Consumers ask for a catalog id (``resolve("groq")``), never a raw keyring
name, so the name lives in exactly one place — ``catalog.yaml``.

``resolve_category`` walks a category in chain order and returns the first
entry that is set. It deliberately does NOT filter by edition relevance:
relevance decides what the UI *offers*, not what runtime may *use* — a key a
user stored on purpose is honoured. ``None`` means "use the category's
fallback" (for web search: the bundled SearXNG).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Optional, Protocol

from .catalog import Catalog, KeyEntry, get_catalog, is_relevant


class KeyStore(Protocol):
    def get_key(self, name: str) -> Optional[str]: ...


@dataclass(frozen=True)
class Resolution:
    """A resolved key. ``value`` is for the consumer only — never serialise it."""

    entry_id: str
    name: str
    value: str

    def __repr__(self) -> str:  # keep values out of logs and tracebacks
        return f"Resolution(entry_id={self.entry_id!r}, name={self.name!r}, value=<redacted>)"


def default_storage() -> KeyStore:
    from okuro.keyring import KeyringStorage

    return KeyringStorage()


def _get(store: KeyStore, name: str) -> Optional[str]:
    try:
        value = store.get_key(name)
    except Exception:
        return None
    return value or None


def _entry(entry_id: str, catalog: Optional[Catalog]) -> KeyEntry:
    cat = catalog or get_catalog()
    e = cat.get(entry_id)
    if e is None:
        raise KeyError(f"unknown key catalog entry: {entry_id!r}")
    return e


def resolve_with_source(
    entry_id: str,
    storage: Optional[KeyStore] = None,
    *,
    catalog: Optional[Catalog] = None,
) -> Optional[Resolution]:
    """First non-empty value across canonical + aliases, with the name it came from."""
    e = _entry(entry_id, catalog)
    store = storage or default_storage()
    for name in e.names:
        value = _get(store, name)
        if value:
            return Resolution(entry_id=e.id, name=name, value=value)
    return None


def resolve(
    entry_id: str,
    storage: Optional[KeyStore] = None,
    *,
    catalog: Optional[Catalog] = None,
) -> Optional[str]:
    """The key value for a catalog entry, or None when absent."""
    r = resolve_with_source(entry_id, storage, catalog=catalog)
    return r.value if r else None


def resolve_category(
    category: str,
    storage: Optional[KeyStore] = None,
    *,
    catalog: Optional[Catalog] = None,
) -> Optional[Resolution]:
    """First SET entry of ``category`` in chain order, or None (→ fallback)."""
    cat = catalog or get_catalog()
    store = storage or default_storage()
    for e in cat.in_category(category):
        r = resolve_with_source(e.id, store, catalog=cat)
        if r:
            return r
    return None


def resolve_all(
    category: str,
    storage: Optional[KeyStore] = None,
    *,
    catalog: Optional[Catalog] = None,
) -> list[Resolution]:
    """Every SET entry of ``category`` in chain order (empty → fallback).

    ``resolve_category`` answers "which key does okuro use first"; a consumer
    that falls through to the next provider when the first one errors needs
    the whole ordered chain, and must not re-derive the order itself.
    """
    cat = catalog or get_catalog()
    store = storage or default_storage()
    out: list[Resolution] = []
    for e in cat.in_category(category):
        r = resolve_with_source(e.id, store, catalog=cat)
        if r:
            out.append(r)
    return out


def present_names(
    entry_id: str,
    storage: Optional[KeyStore] = None,
    *,
    catalog: Optional[Catalog] = None,
) -> list[str]:
    """Every name of an entry that currently holds a value (canonical first)."""
    e = _entry(entry_id, catalog)
    store = storage or default_storage()
    return [n for n in e.names if _get(store, n)]


def _state(relevant: bool, present: bool, test: Optional[dict], source: Optional[str]) -> str:
    if not relevant:
        return "not_relevant"
    if not present:
        return "missing"
    if test and test.get("status") == "invalid" and test.get("source") == source:
        return "invalid"
    return "set"


def status(
    *,
    edition: str,
    storage: Optional[KeyStore] = None,
    catalog: Optional[Catalog] = None,
    has_cli: Optional[Callable[[str], bool]] = None,
    tests: Optional[dict[str, dict]] = None,
) -> dict[str, Any]:
    """Catalog + per-entry state for one edition. Values are never included.

    ``tests`` maps entry id → last probe result (``ProbeResult.public()``).
    """
    cat = catalog or get_catalog()
    store = storage or default_storage()
    tests = tests or {}

    keys: list[dict[str, Any]] = []
    active: dict[str, Optional[str]] = {}
    for c in cat.categories:
        for e in cat.in_category(c.id):
            present = [n for n in e.names if _get(store, n)]
            source = present[0] if present else None
            relevant = is_relevant(e, edition, has_cli=has_cli)
            test = tests.get(e.id)
            row = e.public()
            row.update({
                "set": bool(present),
                "source": source,
                "source_kind": (
                    None if source is None
                    else "canonical" if source == e.canonical else "alias"
                ),
                "duplicates": [n for n in present if n != source],
                "relevant": relevant,
                "test": test,
                "state": _state(relevant, bool(present), test, source),
            })
            keys.append(row)
            if present and c.id not in active:
                active[c.id] = e.id

    return {
        "edition": edition,
        "local_inference": edition != "air",
        "categories": [
            {**c.public(), "active": active.get(c.id)} for c in cat.categories
        ],
        "keys": keys,
    }
