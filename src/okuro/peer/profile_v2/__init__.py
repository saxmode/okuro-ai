# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: peer.profile_v2 — Cognitive Profile v2: a preference configurator
#   (14 sliders in 3 groups + practical choices) compiled to checked
#   instructions. registry = the catalogue (single source of truth).
# index: package docstring
# AGENT_HEADER_END -->
"""Cognitive Profile v2 (spec: draft r3, build contract cc075887).

Modules:
  registry    — the 14 sliders, their poles, the exact instruction text per
                value, the practical choices with closed option sets, and the
                universal floor. Everything else reads it; nothing restates it.
  store       — person_profile_values: get/put per (person, lens), sources,
                confidence defaults, read-time role suggestions.
  select      — which instructions apply to (person, lens): ranking, cap,
                dropped list with reasons.
  migrate_v1  — v1 slider values with a real source → v2 rows.

The LLM-bound read is ``okuro.peer.cognitive_profile.profile_ops_for_llm`` —
the firewall stays in one module.
"""
