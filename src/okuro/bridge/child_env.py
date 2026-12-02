# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: ONE definition of the provider credentials a spawned AI CLI must
#   never inherit from okuro's own environment (owner rule f50fafd9).
# index: CREDENTIAL_PREFIXES | CREDENTIAL_NAMES | is_provider_credential |
#   without_provider_credentials
# AGENT_HEADER_END -->
"""What a provider CLI okuro spawns must NOT inherit.

Owner rule f50fafd9 (2026-10-04): every unattended provider CLI run uses that
CLI's OWN login. An inherited credential overrides it silently:
``claude -p`` with ``ANTHROPIC_API_KEY`` in its environment bills that API key
instead of the logged-in subscription ("always used when present", Claude Code
docs) — audit 2026-11-12 found the bridge passing it through while the
orchestrator dispatcher stripped it. One definition here, used by every spawn
site, so the next site can not drift.

Stripped from the INHERITED environment only. A caller that sets one of these
on purpose passes it as an explicit override after this filter.
"""

from __future__ import annotations

import os
from typing import Mapping

#: Every ``ANTHROPIC_*``: the API key, an auth token, and a base URL (a proxy
#: can carry its own key — the run would not be on the CLI's login either).
CREDENTIAL_PREFIXES: tuple[str, ...] = ("ANTHROPIC_",)

#: Exact names that switch the Claude CLI to a credential that is not its login.
CREDENTIAL_NAMES: frozenset[str] = frozenset({
    "CLAUDE_CODE_OAUTH_TOKEN",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
    "AWS_BEARER_TOKEN_BEDROCK",
})


def is_provider_credential(name: str) -> bool:
    return name in CREDENTIAL_NAMES or name.startswith(CREDENTIAL_PREFIXES)


def without_provider_credentials(env: Mapping[str, str]) -> dict[str, str]:
    """``env`` minus every provider credential (see module doc), and minus
    the service's own serving tree on PYTHONPATH (:func:`without_serving_path`)."""
    return without_serving_path(
        {k: v for k, v in env.items() if not is_provider_credential(k)})


def without_serving_path(env: Mapping[str, str]) -> dict[str, str]:
    """``env`` with every serving-tree entry removed from PYTHONPATH.

    okuro's services select their code with ``PYTHONPATH=<tree>/src``
    (okuro.system.serving). An agent CLI spawned by a service must not
    inherit it: its okuro hooks, its MCP shim and every ``python`` it runs in
    a worktree would import the service's tree instead of the code the agent
    is working on — and the tree is pruned once nothing serves it. Entries
    the caller set on purpose (anything outside the serving directory) stay.
    """
    out = dict(env)
    raw = out.get("PYTHONPATH")
    if not raw:
        return out
    try:
        from okuro.system.serving import serving_dir

        base = str(serving_dir())
    except Exception:  # noqa: BLE001 — no okuro home: nothing to strip
        return out
    keep = [p for p in raw.split(os.pathsep) if p and not p.startswith(base)]
    if keep:
        out["PYTHONPATH"] = os.pathsep.join(keep)
    else:
        out.pop("PYTHONPATH", None)
    return out


__all__ = ["CREDENTIAL_PREFIXES", "CREDENTIAL_NAMES", "is_provider_credential",
           "without_provider_credentials", "without_serving_path"]
