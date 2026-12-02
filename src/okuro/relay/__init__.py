# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Context Relay — save before compaction, reload after it, on every provider.
# index: none
# AGENT_HEADER_END -->
"""Context Relay — the provider-agnostic core behind the relay hooks.

A long agent session's working state lives in its context window, and the
provider's compaction replaces that with a lossy summary. The relay makes the
agent save its state to okuro (``session_checkpoint``) shortly BEFORE its
provider compacts, and reload it (``bootstrap(resume=...)``) right AFTER.

The relay runs in the provider HOOKS, not in okuro's MCP server: every hook
receives the native session id and the transcript path, while the MCP server
cannot map a Codex or Antigravity session to its transcript. The transcript is
the join — the checkpoint reply carries a marker line the hook reads back.

Stdlib only. A hook runs on every tool call or model call, so this package
must import in milliseconds and must never raise into the agent.

Modules: ``transcript`` (per-provider readers), ``policy`` (where to save),
``engine`` (what to do on each hook event), ``hook`` (stdin/stdout adapter).
"""
