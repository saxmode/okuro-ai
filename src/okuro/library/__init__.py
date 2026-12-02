# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro.library — views over the ingested file library (okuro.files).
#   The gap map: what a project asks about that no ingested document covers.
# index: re-exports from okuro.library.gaps
# AGENT_HEADER_END -->
from okuro.library.gaps import (
    collect_needs,
    distil_needs,
    estimate_gap_map,
    latest_gap_map,
    run_gap_map,
    score_coverage,
)

__all__ = [
    "collect_needs", "distil_needs", "score_coverage",
    "estimate_gap_map", "run_gap_map", "latest_gap_map",
]
