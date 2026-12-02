# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Model-source credential resolution over the okuro keyring.
# index:
#   imports
#   _SOURCE_ENTRY
#   def _spec
#   _SOURCE_KEYS
#   def _storage
#   def resolve_token
#   def auth_header
#   def credential_status
# AGENT_HEADER_END -->
"""Resolve model-source API credentials (HuggingFace, Civitai) from the okuro
keyring — never .env, never hardcoded.

Discovery + acquisition degrade gracefully: a token is only *required* for
gated/private models or to lift anonymous rate limits, so ``resolve_token``
returns None (not an error) when absent. Canonical names are tried first, then
known aliases — stream E found duplicate entries (HF x2, Civitai x3) in the
live keyring; this reads through them without mutating (dedup/deletion is a
user-approved action, surfaced via ``credential_status``).
"""

from __future__ import annotations

from typing import Optional, Protocol

# source -> key catalog entry: each source ADAPTER names its own
# (``sources.Source.credential``), reachable under its name and its aliases.
# The keyring NAMES (canonical + aliases) live in okuro/keys/catalog.yaml —
# the single source of truth — not here.
#
# An installed extension may add the names this machine keeps the same token
# under (okuro.extensions.add_key_names): they are tried first. A credential
# that sat in the keyring under a name nothing looked up once sent Civitai
# categories out unauthenticated — the class the catalog closes for every
# consumer.
def _source_entries() -> dict[str, str]:
    from .sources import ADAPTERS

    out: dict[str, str] = {}
    for a in ADAPTERS.values():
        if a.credential:
            for name in (a.name, *a.aliases):
                out[name] = a.credential
    return out


def _spec(entry_id: str) -> dict:
    from okuro.keys.catalog import entry

    e = entry(entry_id)
    return {"canonical": e.canonical, "aliases": list(e.aliases), "entry": entry_id}


# source -> canonical keyring name + accepted aliases (canonical first),
# derived from the catalog at import time for the adapters registered then;
# a source registered later is read through its adapter (:func:`_names_for`).
_SOURCE_KEYS: dict[str, dict] = {src: _spec(eid) for src, eid in _source_entries().items()}


class _KeyStore(Protocol):
    def get_key(self, name: str) -> Optional[str]: ...


def _storage() -> _KeyStore:
    from okuro.keyring import KeyringStorage

    return KeyringStorage()


def _names_for(source: str) -> list[str]:
    spec = _SOURCE_KEYS.get(source.lower())
    if not spec:
        from .sources import adapter

        a = adapter(source)
        if a is None or not a.credential:
            return []
        spec = _spec(a.credential)
    from okuro import extensions

    # the catalog's read order (keys.catalog.KeyEntry.names): an installed
    # extension's names for the entry first, then canonical, then aliases
    return list(dict.fromkeys([*extensions.key_names(spec.get("entry", "")),
                               spec["canonical"], *spec.get("aliases", [])]))


def _canonical_of(source: str) -> str:
    spec = _SOURCE_KEYS.get(source.lower())
    if not spec:
        from .sources import adapter

        spec = _spec(adapter(source).credential)
    return spec["canonical"]


def resolve_token(source: str, storage: Optional[_KeyStore] = None) -> Optional[str]:
    """First non-empty token for a source across canonical + aliases, else None."""
    store = storage or _storage()
    for name in _names_for(source):
        try:
            value = store.get_key(name)
        except Exception:
            value = None
        if value:
            return value
    return None


def auth_header(source: str, storage: Optional[_KeyStore] = None) -> dict[str, str]:
    """Bearer header for a source, or {} when no credential is present."""
    token = resolve_token(source, storage)
    return {"Authorization": f"Bearer {token}"} if token else {}


def credential_status(storage: Optional[_KeyStore] = None) -> dict[str, dict]:
    """Per-source credential state for the Models page (values never exposed).

    Reports which canonical/alias names are present, so the UI can show
    present/absent and flag duplicates worth canonicalizing — without ever
    deleting (user-approved action).
    """
    from .sources import ADAPTERS

    store = storage or _storage()
    out: dict[str, dict] = {}
    # one row per source (its aliases name the same credential)
    for source in (a.name for a in ADAPTERS.values() if a.credential):
        names = _names_for(source)
        canonical = _canonical_of(source)
        present_names: list[str] = []
        for name in names:
            try:
                if store.get_key(name):
                    present_names.append(name)
            except Exception:
                continue
        out[source] = {
            "present": bool(present_names),
            "canonical": canonical,
            "resolved_from": present_names[0] if present_names else None,
            "duplicates": [n for n in present_names if n != canonical],
        }
    return out
