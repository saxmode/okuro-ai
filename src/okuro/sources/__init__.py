# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro sources — creators, links and collections a user follows,
#          polled on a cadence, transcribed, mined into knowledge + tasks.
#          The native replacement for the external scanner stack.
# index: platforms (fetch) | collections (logged-in fetch) | store (state) |
#        poll (sources-poll + liveness) | extractor (bridge) | ingest (sources-ingest)
# AGENT_HEADER_END -->
"""okuro sources. Entry points: :func:`poll.poll_once`, :func:`ingest.ingest_once`."""
