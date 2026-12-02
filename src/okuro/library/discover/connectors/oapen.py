# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: OAPEN Library connector — the same DSpace OpenSearch + OAI-PMH path
#   as DOAB (okuro.library.discover.connectors.doab); the PDF is resolved from
#   the record's ORE map at fetch time.
# index: def search | def fetch
# AGENT_HEADER_END -->
"""OAPEN. Endpoints and the 403 on downloads from this address: see doab.py.

The network call is doab.http_get — patch that one in tests.
"""

from __future__ import annotations

from okuro.library.discover.connectors import doab
from okuro.library.discover.connectors.base import Candidate

NAME = "oapen"
KINDS = ("book",)
ENABLED = True
NOTE = ("OAPEN via OpenSearch + OAI-PMH. File downloads answered 403 to this address "
        "on 2026-10-13 — search works, ingest may be refused.")


def search(intent: dict, *, limit: int = 10) -> list[Candidate]:
    return doab._search(doab.SITES["oapen"], intent, limit)


def fetch(candidate: dict) -> tuple[bytes, str, str]:
    return doab._fetch(doab.SITES["oapen"], candidate)
