# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro.keys — the semantic key catalog over the keyring (catalog,
#   resolver, validation probes).
# index: imports | __all__
# AGENT_HEADER_END -->
"""okuro keys — which keyring names mean something to okuro.

``okuro.keyring`` is the encrypted container. This package is the meaning
layer on top of it: a data-driven catalog (``catalog.yaml``), a resolver that
consumers use instead of raw keyring names, and cheap validation probes.
"""

from .catalog import (
    Catalog,
    CatalogError,
    KeyEntry,
    canonical_name,
    get_catalog,
    is_relevant,
    key_names,
    load_catalog,
)
from .resolver import (
    Resolution,
    resolve,
    resolve_all,
    resolve_category,
    resolve_with_source,
    status,
)

__all__ = [
    "Catalog",
    "CatalogError",
    "KeyEntry",
    "Resolution",
    "canonical_name",
    "get_catalog",
    "is_relevant",
    "key_names",
    "load_catalog",
    "resolve",
    "resolve_all",
    "resolve_category",
    "resolve_with_source",
    "status",
]
