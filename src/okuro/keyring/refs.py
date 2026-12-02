# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: SECRETS BY NAME — the contract between a model and okuro's keyring.
#   A model only ever handles a secret's NAME; okuro resolves the value
#   server-side, at the point of use, and nothing it returns carries it.
# index: USAGE | SecretRefError | metadata | resolve | parse_ref | resolve_ref
# AGENT_HEADER_END -->
"""Secrets by name (owner rulings 98357b4c + 2e01d825, 2026-10-14).

No secret value may enter a model's context. A value that reaches a model is
repeated by it, persisted by every transcript writer okuro does NOT own (the
CLI's own session files) and sent to the model provider — the redaction seam
(:mod:`okuro.keyring.redact`) can mask okuro's stores, never undo that.

THE CONTRACT
* A model asks about a secret with ``keyring_get`` and learns
  :func:`metadata` — ``{name, exists, updated_at, usage}``. Never the value,
  a prefix, a length or a hash. Every session type, no exception.
* A tool that needs a credential takes its NAME (``token_key``,
  ``secret_key``, ``password_key``, ``secret``) and calls :func:`resolve`
  inside its handler. The value lives in that handler's locals only.
* A shell command that needs one runs under
  ``okuro secret run VAR=<name> -- <command>``: the value is put into the
  child's environment only and the child's output is redacted.
* Everything an okuro tool returns to a model passes the redaction seam
  (``okuro.mcp._registry.call_tool_impl``), so a handler that echoes a value
  by accident still returns ``[secret:<name>]``.

:func:`resolve` is the narrow SERVER-SIDE API. It must never be reachable
from a tool whose result carries what it returned.
"""

from __future__ import annotations

from typing import Any, Optional

#: What ``keyring_get`` tells a model to do instead of fetching a value.
USAGE = (
    "Pass the NAME to the tool that needs it (its token_key / secret_key / "
    "password_key / secret parameter); okuro resolves the value server-side. "
    "For a shell command: okuro secret run VAR=<name> -- <command> "
    "(the value goes into the child's environment only; its output is redacted)."
)

#: Reference prefixes a config value may carry instead of a literal value.
#: ``keyring:`` is the older spelling (external MCP server headers).
REF_PREFIXES = ("secret:", "keyring:")


class SecretRefError(KeyError):
    """A named secret could not be resolved. Carries the NAME, never a value."""

    def __init__(self, name: str, reason: str = "not found") -> None:
        super().__init__(name)
        self.name = name
        self.reason = reason

    def __str__(self) -> str:  # KeyError would repr() the arg
        return f"secret {self.name!r}: {self.reason}"


def _storage(storage: Any = None) -> Any:
    if storage is not None:
        return storage
    from okuro.keyring.mcp_tools import _get_storage

    return _get_storage()


def metadata(name: str, storage: Any = None) -> dict:
    """What a model may know about a secret: ``{name, exists, updated_at,
    usage}``. Never raises — an unreadable vault answers ``{error}``."""
    name = str(name or "")
    try:
        info = dict(_storage(storage).key_metadata(name))
    except Exception as exc:  # noqa: BLE001 — never leak detail, only the class
        return {"name": name, "error": type(exc).__name__, "usage": USAGE}
    info["usage"] = USAGE
    return info


def resolve(name: str, storage: Any = None) -> str:
    """The VALUE of secret ``name`` — server-side code only.

    Raises :class:`SecretRefError` (name only) when it is missing or the vault
    cannot be read. The caller must keep the value out of anything it returns.
    """
    name = str(name or "").strip()
    if not name:
        raise SecretRefError("", "no secret name given")
    try:
        value = _storage(storage).get_key(name)
    except Exception as exc:  # noqa: BLE001
        raise SecretRefError(name, f"keyring unreadable ({type(exc).__name__})") from None
    if value is None:
        raise SecretRefError(name)
    return value


def resolve_for(name: str, destination: str, storage: Any = None) -> str:
    """The VALUE of ``name`` for sending to ``destination`` — or
    :class:`SecretRefError` when that host is not the secret's
    (:mod:`okuro.keyring.scope`). Every sink whose caller picks BOTH the
    secret name and the URL must use this, never :func:`resolve`."""
    from okuro.keyring import scope

    store = storage if storage is not None else _fresh_storage()
    value = resolve(name, store)
    if not value:  # an empty entry sends nothing; the caller reports it
        return value
    scope.check(str(name).strip(), value, destination, store)
    return value


def _fresh_storage() -> Any:
    """A vault opened for this one call — what the sinks did before
    resolve_for existed (a per-call store, never the MCP server's cached one)."""
    from okuro.keyring import storage as _st

    return _st.KeyringStorage()


def parse_ref(value: Any) -> Optional[str]:
    """The secret NAME a ``secret:<name>`` / ``keyring:<name>`` reference
    names, else ``None`` (a literal)."""
    if not isinstance(value, str):
        return None
    for prefix in REF_PREFIXES:
        if value.startswith(prefix) and len(value) > len(prefix):
            return value[len(prefix):]
    return None


def resolve_ref(value: Any, storage: Any = None) -> str:
    """``value`` with a secret reference resolved; a literal is returned as is."""
    name = parse_ref(value)
    return resolve(name, storage) if name is not None else str(value)


__all__ = [
    "REF_PREFIXES",
    "SecretRefError",
    "USAGE",
    "metadata",
    "parse_ref",
    "resolve",
    "resolve_ref",
    "resolve_for",
]
