# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: WHERE A RUN'S RESULTS ARE (isolated-try-proof, 2026-11-02). okuro's
#          catalog — Modules, Recipes, their test-run rows — is okuro.db's and
#          stays there. A run's RESULTS (Made items with their meta.run
#          record) sit where they were written: okuro.db, or an isolation's
#          store when the Try was made inside it (jobs/work OUTPUTS_ONLY →
#          isolation.outputs_into). MEASURED: three readers in a row assumed
#          okuro.db — the deck, the review aid, and the proof (recipes._evidence
#          read assets via recipes._db = isolation.unscoped, so 5 batches of an
#          isolated Try recorded proof "none" and its Recipe stayed a draft: "MODE
#          NOT PROVEN"). Every reader of a run's results for PROOF or EVIDENCE
#          (counts, ids, recorded mode/graph — nothing shown) asks this module.
#          Readers that SHOW results choose the store per request instead
#          (golive.results_store): an isolation's content is shown only to a
#          request served inside it.
#          isolation-make-seams (2026-11-02): Make's own readers asked okuro.db
#          too — the model shelf's facts (an isolation-only model "No result of
#          it in Made yet", normal ids as dead tiles inside the isolation) and
#          the time estimates (isolated runs never counted). They read the
#          RUNNING SCOPE's store: :func:`here`
#          for what is shown by id, :func:`readable` for measured times (an
#          isolation may read okuro's; okuro never reads an isolation's).
# index: stores (the stores, in order) | query (one SELECT on every store)
#        here (the scope's own store) | readable (the scope's + okuro's, for times)
# AGENT_HEADER_END -->
"""The asset stores that hold a run's results, for proof, evidence and Make."""

from __future__ import annotations

import logging
from typing import Any, Iterable, Optional

log = logging.getLogger(__name__)


def stores(db: Any = None) -> list:
    """The asset stores a run's results may sit in, each once, in order:
    the store this work writes into now (isolation.output_scope — a running
    isolated job, or isolated work), okuro's (``db`` resolved through
    isolation.unscoped: the catalog handle a caller passes, else okuro.db),
    then every registered isolation's store that exists on disk — read only,
    no unlocked session needed: a proof counts and compares, it shows nothing."""
    from okuro import extensions
    from okuro.extensions import isolation as ISO

    out: list = []
    here = ISO.output_scope()
    if here is not None:
        out.append(here.db())
    out.append(ISO.unscoped(db))
    for iso in extensions.isolations():
        try:
            if (iso.home / "store.db").is_file():
                out.append(iso.db())
        except Exception as exc:  # noqa: BLE001 — an unreadable store adds nothing
            log.warning("run results: store of %s not opened (%s)", iso.name,
                        type(exc).__name__)
    seen: set = set()
    return [s for s in out if not (id(s) in seen or seen.add(id(s)))]


def readable(db: Any = None) -> list:
    """The asset stores a reader of MEASURED numbers (times — nothing shown
    by id) reads in the running scope — the asset store's own read rule
    (assets.store.readable_stores: the isolation's store, then okuro's;
    outside one okuro's alone), okuro's being ``db`` resolved through
    isolation.unscoped (the caller's handle, else okuro.db). An isolation
    may read okuro's; okuro never reads an isolation's."""
    from okuro.assets.store import readable_stores
    from okuro.extensions import isolation as ISO

    # readable_stores names okuro's store last; the caller's handle stands for it
    return [d for d, _ in readable_stores()[:-1]] + [ISO.unscoped(db)]


def here(db: Any = None):
    """THE asset store whose results the running work SHOWS: the scope's own
    (:func:`readable`'s first — inside an isolation its store only, where
    okuro's result ids would be dead tiles; else okuro's)."""
    return readable(db)[0]


def query(sql: str, args: Iterable = (), *, db: Any = None,
          among: Optional[list] = None) -> list[dict]:
    """``sql`` — a SELECT over ``assets`` returning an ``id`` column — on every
    store of :func:`stores` (``among``: these stores instead); rows
    concatenated in store order, each id once. A store that cannot answer is
    skipped (logged), never a reason to read somewhere else."""
    rows: list[dict] = []
    seen: set = set()
    for s in (stores(db) if among is None else among):
        try:
            got = s.fetchall(sql, tuple(args))
        except Exception as exc:  # noqa: BLE001 — e.g. a store without the table yet
            log.debug("run results: a store did not answer (%s)", exc)
            continue
        for r in got:
            rid = dict(r).get("id")
            if rid is not None and rid in seen:
                continue
            seen.add(rid)
            rows.append(r)
    return rows


__all__ = ["here", "query", "readable", "stores"]
