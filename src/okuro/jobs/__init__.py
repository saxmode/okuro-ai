# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro.jobs — durable long steps for the orchestrator and onboarding
#          (package O4). Public API: start / state / wait_condition / cancel /
#          reconcile; kinds via register_kind (O6: pull, test_batch, research
#          — work modules run by okuro.jobs.work). Store: the `jobs` table
#          (migration 182) — make_jobs stays Make's own store.
# index: re-exports
# AGENT_HEADER_END -->
"""Durable jobs: each one runs in its own systemd user unit okuro-job-<id>.

See :mod:`okuro.jobs.runner` for the contract and the outcome table.
"""

from okuro.jobs.kinds import KINDS, JobRefused, Kind, register_kind
from okuro.jobs.runner import (JobRunner, cancel, cancel_for_task, reconcile, start, state,
                               wait_condition)

__all__ = ["KINDS", "JobRefused", "JobRunner", "Kind", "cancel", "cancel_for_task", "reconcile",
           "register_kind", "start", "state",
           "wait_condition"]
