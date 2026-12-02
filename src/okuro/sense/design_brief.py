# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The design brief okuro's MCP server adds, once per session, to the
#   first okuro tool call that names a web-UI page file — built live from the
#   owner's design rulebook and the okuro-ui-designer role. Provider-agnostic.
# index: imports | surfaces | is_ui_path | trigger | build_brief | brief_for_call
# AGENT_HEADER_END -->
"""The design brief at the first web-UI touch (owner decision B, trigger part;
seam chosen 2026-11-21: "A" — okuro's MCP server, not a provider hook).

THE GAP IT CLOSES. Design guidance reached only the agent that picked the
okuro-ui-designer role. Implementers that never pick it — `frontend-engineer`,
a Studio session, any agent fixing a page bug — worked blind, and the audit
(2026-11-19) measured the result: 76 of 87 views flat, 3,786 raw size
utilities against 243 type roles.

WHY THE MCP SERVER. okuro is provider-agnostic: Claude Code, Codex, Cursor,
Antigravity and Gemini all reach okuro through the same MCP server, and none of
them shares a hook surface. The tool protocol tells every agent to read a file's
header through cortex before editing it, so the first okuro call that names a
UI page file is the moment it is about to work on one. A host hook in one
provider would reach one provider (owner, 2026-11-21: never).

WHAT IT DOES. The first okuro tool call in a session whose arguments name a
file under the web UI's page surfaces — or the `okuro-web` stack — carries the
brief above its result: the role's BUILD step and first constraint, the seven
templates with their first-glance question, the type roles with their classes,
the gates that will fail, and where the live rules are. Once per session.

ONE SOURCE, READ LIVE. Templates and roles come from `rulebook.tables()`, the
step and the constraint from the role record, so a rule the owner changes in
/system/design reaches the next brief; this file holds no rule of its own.

ADVISORY, AND MEASURED AS SUCH. It never refuses a call. okuro's own corpus
says generic nudges do not change behaviour (cortex nudge n=80, p=0.215); this
one is different in kind (once, on the exact surface, the rules themselves),
and that is a claim to measure: every brief carries the tag `[okuro·design]`,
so trace_search finds the sessions that got it and their next UI edits.

LIMIT. It sees only okuro tool arguments: an agent that never consults okuro
before editing a page gets no brief. The gates (type and colour ratchets,
the co-presence gate) stay the backstop for every provider.
"""

from __future__ import annotations

import re
from pathlib import Path

from okuro.sense.session_state import get_session_state

TAG = "[okuro·design]"
#: The web UI's page surfaces, by repo-relative segment — a worktree path
#: matches as well as the main tree's. Tests are not pages.
UI_ROOT = "src/okuro/web/frontend/src/"
UI_SURFACES = ("pages/", "components/", "shell/mounts/", "shell/views/")
UI_SUFFIXES = (".tsx", ".css")
_TEST = re.compile(r"(\.test\.|/__tests__/|/tests/)")
#: The built-in stack whose components ARE the web UI's.
UI_STACK = "okuro-web"
ROLE_ID = "okuro-ui-designer"
_STATE_KEY = "design_brief_sent"


def is_ui_path(path: str) -> bool:
    """True for a page, component or shell-mount source of okuro's web UI."""
    p = (path or "").replace("\\", "/")
    i = p.find(UI_ROOT)
    if i < 0 or not p.endswith(UI_SUFFIXES) or _TEST.search(p):
        return False
    return p[i + len(UI_ROOT):].startswith(UI_SURFACES)


def trigger(arguments: dict) -> str | None:
    """The UI page path or the `okuro-web` stack named in a call's arguments."""
    for value in (arguments or {}).values():
        if not isinstance(value, str):
            continue
        if value == UI_STACK:
            return UI_STACK
        if is_ui_path(value):
            return value
    return None


def _role_parts() -> tuple[str | None, str | None]:
    """The role's BUILD step and its first constraint, from the role record."""
    try:
        import yaml

        from okuro.roles.registry import get_role
        from okuro.roles.repair_plan import micro_items

        data = yaml.safe_load((get_role(ROLE_ID) or {}).get("content") or "") or {}
        # The ONE micro-field reader: a scalar list field is legal YAML, and
        # iterating it made the BUILD step vanish and the first constraint one
        # character long (todo 9f7698a4).
        steps = [re.sub(r"^\d+[.)]\s*", "", str(s)) for s in micro_items(data.get("protocol"), 50)]
        build = next((s for s in steps if s.startswith("BUILD")), None)
        constraints = micro_items(data.get("constraints"), 50)
        return (build, constraints[0] if constraints else None)
    except Exception:
        return None, None


def build_brief(hit: str) -> str:
    """The brief, read live from the rulebook and the role."""
    what = "okuro's web UI" if hit == UI_STACK else f"okuro's web UI ({Path(hit).name})"
    head = f"{TAG} You are working on {what}. Read once, before you edit a page:"
    tail = (
        "LIVE RULES: stack_design_rules(kind=…) — cite rule ids, never copy them · "
        "components: stack_components('okuro-web') · full role: roles_get('okuro-ui-designer').\n"
        "GATES that fail your tests: a raw size/weight/case/tracking (type-literals ratchet) · "
        "a colour literal · a control okuro cannot point at (co-presence gate + ui_manual.json)."
    )
    try:
        from okuro.design_engine import rulebook

        t = rulebook.tables()
        templates = " · ".join(f"{x['name']} — {x['question']}" for x in t.get("template", []))
        roles = " · ".join(
            f"{r['name']} {r['css']}"
            + ("" if r.get("ink") in (None, "fg") or f"text-{r['ink']}" in r["css"] else f" text-{r['ink']}")
            for r in t.get("role", [])
        )
    except Exception:
        return f"{head}\n{tail}"
    build, constraint = _role_parts()
    lines = [head]
    if build:
        lines.append(f"ROLE {ROLE_ID} · {build}")
    if constraint:
        lines.append(f"FIRST CONSTRAINT: {constraint}")
    lines += [f"TEMPLATES: {templates}", f"TYPE ROLES: {roles}", tail]
    return "\n".join(lines)


def brief_for_call(name: str, arguments: dict) -> str | None:
    """The brief for this call when it is the session's first web-UI touch."""
    state = get_session_state()
    if state.get(_STATE_KEY):
        return None
    hit = trigger(arguments)
    if not hit:
        return None
    state[_STATE_KEY] = {"tool": name, "hit": hit}
    try:
        return build_brief(hit)
    except Exception:
        return None
