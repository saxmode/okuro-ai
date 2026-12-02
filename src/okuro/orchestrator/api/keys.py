# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Keys API — the semantic key catalog over the keyring: list catalog +
#   status for this host's edition, save / remove / test one catalog key.
#   Writes and tests require an unlocked keyring session (same gate as
#   /api/keyring). Responses never carry a key value.
# index:
#   imports
#   router
#   class KeyValueRequest
#   def _require_local
#   def _detect_edition
#   def _default_storage
#   def _probe_cache
#   def _keyring_initialized
#   def _peek_session_store
#   def _require_session
#   def _user_entry
#   def _writable
#   def _status
#   def _row
#   def list_keys
#   def save_key
#   def remove_key
#   def run_key_test
# AGENT_HEADER_END -->
"""``/api/keys`` — okuro's semantic key interface.

``/api/keyring`` is the technical view (any name, any value). This router is
the meaning layer: only catalog entries (``okuro/keys/catalog.yaml``), shown
with what they unlock, where to get them and whether they matter on this
edition.

Gates (identical to ``/api/keyring``):

- every route is loopback-only;
- ``PUT`` / ``DELETE`` / ``POST …/test`` need ``X-Keyring-Session`` from
  ``POST /api/keyring/unlock`` (a test reads the stored value server-side and
  sends it to the vendor, so it is gated like a read of the value);
- ``GET`` reports names + presence only and uses the unlocked session store
  when one is supplied, else the default store the services themselves read.

Entries with ``managed_by`` (Telegram → Settings › Integrations) are listed
but not writable here — the owning panel stays the one write path.
"""

from __future__ import annotations

import logging
from functools import lru_cache
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from okuro.keys.catalog import KeyEntry, get_catalog
from okuro.keys.probes import ProbeCache, default_cache, probe_key
from okuro.keys.resolver import present_names, status as key_status

logger = logging.getLogger("okuro.orchestrator.api.keys")

router = APIRouter(prefix="/api/keys", tags=["keys"])


class KeyValueRequest(BaseModel):
    value: str = Field(..., min_length=1, max_length=8192)


def _require_local(request: Request) -> None:
    from okuro.orchestrator.api.main import _require_loopback

    _require_loopback(request)


@lru_cache(maxsize=1)
def _detect_edition() -> str:
    """This host's edition, probed once per process (GPU probe is not free).

    Degrades to 'air' on a probe fault — the conservative answer: it only
    hides local-model keys, never an LLM-provider credential.
    """
    try:
        from okuro.ai_models.edition import detect_edition
        from okuro.capability import capabilities

        return detect_edition(capabilities())
    except Exception as exc:  # noqa: BLE001
        logger.warning("edition detection failed (%s) — assuming 'air'", exc)
        return "air"


def _default_storage():
    from okuro.keyring import KeyringStorage

    return KeyringStorage()


def _probe_cache() -> ProbeCache:
    return default_cache()


def _keyring_initialized() -> bool:
    try:
        from okuro.keyring import KeyringStorage

        return KeyringStorage().is_initialized
    except Exception:  # noqa: BLE001
        return False


def _peek_session_store(request: Request):
    """The unlocked session store if the caller sent a live session, else None."""
    from okuro.orchestrator.api import keyring as kr

    if not kr._session_token_from_request(request):
        return None
    try:
        return kr._require_unlocked(request)
    except HTTPException:
        return None


def _require_session(request: Request):
    from okuro.orchestrator.api import keyring as kr

    return kr._require_unlocked(request)


def _user_entry(entry_id: str) -> KeyEntry:
    e = get_catalog().get(entry_id)
    if e is None or e.internal:
        raise HTTPException(404, f"Unknown key '{entry_id}'")
    return e


def _writable(e: KeyEntry) -> None:
    if e.managed_by:
        raise HTTPException(
            409, f"{e.label} is managed in {e.managed_by['label']} — change it there",
        )


def _status(store) -> dict[str, Any]:
    return key_status(edition=_detect_edition(), storage=store, tests=_probe_cache().all())


def _row(store, entry_id: str) -> Optional[dict]:
    for row in _status(store)["keys"]:
        if row["id"] == entry_id:
            return row
    return None


@router.get("")
def list_keys(request: Request) -> dict[str, Any]:
    """Catalog + per-key status for this host's edition. Never values."""
    _require_local(request)
    session_store = _peek_session_store(request)
    store = session_store or _default_storage()
    try:
        out = _status(store)
    except Exception as exc:  # noqa: BLE001
        logger.exception("key status failed")
        raise HTTPException(500, f"Key status failed: {type(exc).__name__}")
    out["keyring"] = {
        "initialized": _keyring_initialized(),
        "unlocked": session_store is not None,
    }
    return out


@router.put("/{entry_id}")
def save_key(entry_id: str, body: KeyValueRequest, request: Request) -> dict[str, Any]:
    """Store a catalog key under its CANONICAL keyring name."""
    _require_local(request)
    store = _require_session(request)
    e = _user_entry(entry_id)
    _writable(e)
    value = body.value.strip()
    if not value:
        raise HTTPException(400, "Key value is empty")
    try:
        store.set_key(e.canonical, value)
    except Exception as exc:  # noqa: BLE001
        logger.exception("save_key failed for %s", e.id)
        raise HTTPException(500, f"Save failed: {type(exc).__name__}")
    _probe_cache().clear(e.id)  # the old verdict is about a different value
    return {"status": "saved", "id": e.id, "name": e.canonical, "key": _row(store, e.id)}


@router.delete("/{entry_id}")
def remove_key(entry_id: str, request: Request) -> dict[str, Any]:
    """Remove the key: every catalog name that currently holds a value.

    Removing only the canonical name would leave an alias resolving, so the
    key would look removed while okuro kept using it.
    """
    _require_local(request)
    store = _require_session(request)
    e = _user_entry(entry_id)
    _writable(e)
    names = present_names(e.id, store)
    if not names:
        raise HTTPException(404, f"{e.label} is not stored")
    removed = []
    for n in names:
        try:
            if store.delete_key(n):
                removed.append(n)
        except Exception as exc:  # noqa: BLE001
            logger.exception("remove_key failed for %s", e.id)
            raise HTTPException(500, f"Remove failed: {type(exc).__name__}")
    _probe_cache().clear(e.id)
    return {"status": "removed", "id": e.id, "removed": removed, "key": _row(store, e.id)}


@router.post("/{entry_id}/test")
def run_key_test(entry_id: str, request: Request) -> dict[str, Any]:
    """Run the entry's validation probe against the stored key."""
    _require_local(request)
    store = _require_session(request)
    e = _user_entry(entry_id)
    result = probe_key(e.id, store, cache=_probe_cache())
    return {"id": e.id, "result": result.public(), "key": _row(store, e.id)}
