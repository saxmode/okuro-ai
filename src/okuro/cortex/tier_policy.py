# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Repo retrieval-depth policy — decides whether a project's files get
#   neural embeddings (depth "semantic") or stay FTS/BM25 + code graph only
#   ("graph"). The graph floor lets okuro run on hosts with no embedding model.
#   Owns the depth vocabulary and its legacy air/advanced/pro aliases.
# index:
#   DEPTHS / LEGACY_DEPTHS / def normalize_depth
#   def host_can_embed
#   def project_tier
#   def should_embed
# AGENT_HEADER_END -->
"""Where a managed repo's retrieval depth is enforced.

A repo's depth is chosen per repo (managed_repos.tier):

  graph     code graph + BM25/FTS only — NO neural model (CPU-only safe)
  semantic  + neural embeddings (needs a runnable embedding backend)

Depth is not a tier. okuro's only tier is the edition (air / advanced / pro);
the depth values were renamed from air/advanced/pro on 2026-10-05 so those
words mean the edition alone, and "pro" (SCIP cross-repo) was dropped because
it was never built (migration 189 maps stored rows; LEGACY_DEPTHS maps input).

should_embed() is the single decision point the cortex indexer consults. It is
conservative for backward-compat: a project with no managed_repos row (every
pre-existing okuro project) keeps embeddings. Only an explicit graph-depth
managed repo — or a host that literally cannot embed — drops to the FTS floor.
"""

from __future__ import annotations

import os

# Global kill switch: set to force the FTS-only floor everywhere regardless of
# per-repo tier (e.g. a constrained host, or to shrink the index).
EMBED_DISABLED_ENV = "OKURO_EMBED_DISABLED"

GRAPH = "graph"
SEMANTIC = "semantic"
# Ascending. The column's CHECK constraint (migration 189) lists the same.
DEPTHS: tuple[str, ...] = (GRAPH, SEMANTIC)
DEFAULT_DEPTH = GRAPH
# Pre-2026-10-05 values, still accepted from API / MCP callers.
LEGACY_DEPTHS = {"air": GRAPH, "advanced": SEMANTIC, "pro": SEMANTIC}


def normalize_depth(value: str | None) -> str:
    """A depth from a current or legacy name; ValueError when it is neither."""
    v = (value or "").strip().lower()
    v = LEGACY_DEPTHS.get(v, v)
    if v not in DEPTHS:
        raise ValueError(f"invalid depth {value!r} ({' | '.join(DEPTHS)})")
    return v


def host_can_embed() -> bool:
    """True when this host can actually run an embedding model.

    Backed by embed.client.is_available() (sentence-transformers present). A
    CPU-only laptop that skipped the embed extras returns False, so cortex
    degrades to the air floor instead of crashing on model load.
    """
    if os.environ.get(EMBED_DISABLED_ENV, "").strip().lower() in ("1", "true", "yes"):
        return False
    try:
        from okuro.embed.client import is_available

        return is_available()
    except Exception:
        return False


def project_tier(project: str | None, db=None) -> str | None:
    """Return a managed repo's depth (graph|semantic), or None if unmanaged.

    Unmanaged projects (no managed_repos row) return None — callers treat that
    as 'keep existing behavior' (embed). Tolerant of a pre-081 DB with no table.
    """
    if not project:
        return None
    try:
        if db is None:
            from okuro.db import get_db

            db = get_db()
        row = db.fetchone("SELECT tier FROM managed_repos WHERE id = ?", (project,))
        return row["tier"] if row else None
    except Exception:
        return None


def should_embed(project: str | None, db=None) -> bool:
    """Decide whether ``project``'s files should be neural-embedded.

    False (FTS-only floor) when: the host can't embed, OR the project is a
    managed repo explicitly at graph depth. True otherwise — including every
    unmanaged project, so existing okuro projects are never regressed.
    """
    if not host_can_embed():
        return False
    return project_tier(project, db) != GRAPH
