# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro.library.discover — find open-licence books, textbooks, papers
#   and standards matching what a project and its owner actually work on,
#   pull them into the file library with provenance + licence, and watch for
#   new releases on a schedule.
# index: re-exports from intents, run, watch, connectors
# AGENT_HEADER_END -->
"""Library discover.

    intents.build_intents   signals (gap needs · profile expertise · role domains) → Intents
    connectors.*            DOAB · OAPEN · arXiv · OpenStax · OTL · RFC · OpenAlex (open licences only)
    quality.enrich          OpenAlex: venue, citations, retraction → tier reviewed|preprint|unknown|retracted
    score.score             relevance · novelty · authority (tier + citations) → one score with a why
    run.discover            all of the above → library_candidates
    run.fetch_and_ingest    one candidate → okuro.files + file_sources (okuro downloads it)
    run.attach_bytes/_path  the owner's download of a refused candidate → the same ingest
    watch.*                 scheduled runs: suggest (brief) or auto (ingest + brief)
"""

from okuro.library.discover.intents import build_intents, update_intent
from okuro.library.discover.run import (
    attach_bytes, attach_path, discover, dismiss, enrich_project, estimate_discover, fetch_and_ingest,
)
from okuro.library.discover.watch import watch_add, watch_list, watch_remove, watch_run

__all__ = ["build_intents", "update_intent", "discover", "estimate_discover", "enrich_project",
           "fetch_and_ingest", "attach_bytes", "attach_path", "dismiss", "watch_add", "watch_list", "watch_remove", "watch_run"]
