# SPDX-License-Identifier: Apache-2.0
"""okuro.net — the one guarded path out of this machine.

Every outbound fetch of a URL that a user or a model supplied goes through
:mod:`okuro.net.guard`. See that module for the threat model and the rules.
"""

from __future__ import annotations

from .guard import (  # noqa: F401
    CLOUD_METADATA_HOSTS,
    INTERNAL_HOSTS,
    INTERNAL_SUFFIXES,
    PUBLIC_PORTS,
    GuardedResponse,
    Spool,
    UnsafeURL,
    assert_safe_url,
    guarded_get,
    pinned_request,
)

__all__ = [
    "CLOUD_METADATA_HOSTS",
    "INTERNAL_HOSTS",
    "INTERNAL_SUFFIXES",
    "PUBLIC_PORTS",
    "GuardedResponse",
    "Spool",
    "UnsafeURL",
    "assert_safe_url",
    "guarded_get",
    "pinned_request",
]
