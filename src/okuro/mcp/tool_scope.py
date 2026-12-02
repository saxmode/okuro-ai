# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Per-session tool SCOPE — which okuro tools a chat session can see and
#   call (core + the page's section), enforced on /mcp/v1 tools/list AND on call.
# index:
#   imports
#   CORE_TOOLS / SECTIONS
#   def normalize_allow / allowed
#   def section_for_route / allow_for_section
#   def session_scope / set_session_scope / scope_summary
# AGENT_HEADER_END -->
"""Minimised tool surface for the chat side panel (owner ruling 2, 2026-10-13).

A panel session does not get okuro's ~260 tools. It gets CORE — bootstrap,
memory, ui_context, progress, the act-in-context tools — plus the module of
the section the user opened it on (Knowledge, Notes, Flow, Tasks, People,
Settings). ``/tools all`` widens it for the session.

WHERE IT LIVES. ``sessions_inline.tool_surfaces`` (migration 168) already
means VISIBILITY — "whether the tool is listed to the model at all", next to
the per-session switch for outside servers (``{"disabled": [...]}``). The
scope is the same kind of fact, so it is one more key in the same column:
``{"scope": {"section": "knowledge", "allow": ["cortex_*", ...]}}``. No
migration; the outside-server writer keeps keys it does not own.

ENFORCED IN TWO PLACES, like the outside-server switch: ``list_tools_impl``
lists only allowed names to a scoped session, and ``call_tool_impl`` refuses
a name outside the scope — a model that remembers a tool from before cannot
reach it. A session with no scope key (orchestrator subagents, Solve, the
chat page, ``/tools all``) is unfiltered.

A SCOPE CHANGE NEEDS A RE-ATTACH. The CLI lists tools once, at MCP connect.
``PUT /api/chat/sessions/{id}/scope`` writes the column; the panel then
re-attaches (the ``/mcp reconnect okuro`` path) so the fresh connection lists
the new set.
"""

from __future__ import annotations

import fnmatch
import json
from typing import Any, Iterable, Optional

#: Every scoped session sees these (owner ruling 2) …
_OWNER_CORE: tuple[str, ...] = (
    "bootstrap",
    "bootstrap_project",
    "read_memory",
    "write_memory",
    "capture_thought",
    "ui_context",
    "log_progress",
    "session_report",
    "session_closeout",
)


def core_tools() -> tuple[str, ...]:
    """… plus ``ui_stream`` and every act-in-context tool, so a chat can act
    in Notes or Flow from any page (ruling 4 needs it; ruling 2's list
    predates it)."""
    from okuro.web.ui_stream import act_tools

    out = list(_OWNER_CORE) + ["ui_stream", "ui_point", "ui_walk", "ui_manual", "ui_guide"]
    for name in act_tools():
        if name not in out:
            out.append(name)
    return tuple(out)


#: The panel's OWN tools: how it answers "where / how do I …" by showing the
#: user (ui_manual finds the control, ui_point / ui_guide / ui_walk show it,
#: ui_context re-reads the view). A chat / panel session's ``tools/list`` marks
#: exactly these ``anthropic/alwaysLoad`` (see :data:`ALWAYS_LOAD_META_KEY`), so
#: Claude Code puts their schemas in the FIRST prompt instead of deferring them
#: behind ``ToolSearch``. Measured 2026-11-08 (haiku, deployed app): a panel turn
#: opened with ToolSearch -> call -> ToolSearch again for ui_point, a model turn
#: each. Every name must be in :func:`core_tools` — a scoped panel lists core, so
#: a name outside it would be marked on nobody (tests/mcp/test_chat_hot_tools.py).
#: Kept to five on purpose: ~1.6k tokens of schema per turn-1 prompt; the domain
#: tools of a section (and ``bootstrap``) stay deferred until a question needs them.
PANEL_UPFRONT_TOOLS: tuple[str, ...] = (
    "ui_manual", "ui_point", "ui_guide", "ui_walk", "ui_context",
)

#: The ``_meta`` key of a ``tools/list`` entry that Claude Code reads (docs:
#: "Scale with MCP tool search" -> "Mark a tool to load upfront", Claude Code
#: >= 2.1.285): ``true`` = the tool's schema is in the first prompt, not deferred.
ALWAYS_LOAD_META_KEY = "anthropic/alwaysLoad"


#: section -> label, the routes (topic, leaf) that open on it, its tools.
SECTIONS: dict[str, dict[str, Any]] = {
    "knowledge": {
        "label": "Knowledge",
        "routes": (("know", "knowledge"), ("know", "corpora"), ("know", "cortex"),
                   ("know", "repos"), ("know", "brain"), ("know", "lessons")),
        # READING AND CONSUMING knowledge only (owner ruling 2026-10-14): the
        # patterns this replaced (file_* library_* corpus_* cortex_*) listed
        # 42 tools incl. ingest, delete, rename, rebuild, corpus add/remove/
        # sync, watches, intent edits and cortex internals. Exact names, so a
        # new admin tool under one of those prefixes is not listed by default.
        # library_consensus makes one LLM call over ingested files and writes
        # its report — consuming, not administering. `/tools all` widens.
        "tools": ("file_list", "file_read", "file_search", "file_claims_list",
                  "file_versions", "file_diff",
                  "library_gaps_latest", "library_consensus", "library_consensus_runs",
                  "library_discover_candidates",
                  "corpus_list",
                  "cortex_search", "cortex_search_code",
                  "note_get", "note_list", "note_search", "note_backlinks", "note_folders"),
    },
    "notes": {
        "label": "Notes",
        "routes": (("know", "notes"),),
        "tools": ("note_*",),
    },
    "flow": {
        "label": "Flow",
        "routes": (("work", "flow"),),
        # A flow links okuro artifacts and shows them in its reader; keeping
        # the two in step (flow_designer_sync) means reading the report and
        # writing its next version — exact names, no delete or evict.
        "tools": ("flow_designer_*", "artifact_get", "artifact_search", "artifact_write"),
    },
    "tasks": {
        "label": "Tasks",
        # START · INBOX is where todos are LISTED (its rows and its board) —
        # a chat opened there must reach todo_* (co-presence goes to them).
        "routes": (("work", "tasks"), ("work", "projects"), ("start", "inbox")),
        "tools": ("orchestrator_*", "todo_*"),
    },
    "people": {
        "label": "People",
        "routes": (("deliver", "people"),),
        "tools": ("person_*",),
    },
    "settings": {
        "label": "Settings",
        "routes": (("system", "settings"),),
        "tools": ("get_profile",),
    },
    "system": {
        "label": "System",
        # The SYSTEM pages that show the machine (services, health, GPU): a
        # chat opened there can READ what the page shows (2026-11-06 — before,
        # these were "core" and the model told the user to switch on all
        # tools). Exact names, read tier only (tool_tiers "sysinfo_*"): never
        # gpu_reclaim, recheck_disk_health or anything that starts, stops or
        # restarts — a new sysinfo tool is not listed until it is named here.
        "routes": (("system", "services"), ("system", "health"), ("system", "gpu")),
        "tools": ("sysinfo_service_health", "sysinfo_system_overview",
                  "sysinfo_gpu_status", "sysinfo_storage_status",
                  "sysinfo_docker_status", "sysinfo_disk_health",
                  "sysinfo_port_status"),
    },
}

#: Any other page: core only.
CORE_SECTION = "core"
#: No scope at all (``/tools all``).
ALL_SECTION = "all"


def normalize_allow(tools: Optional[Iterable[Any]]) -> Optional[list[str]]:
    """``registry.create(tools=...)`` input -> allow patterns, or None.

    Accepts tool names, ``fnmatch`` patterns (``note_*``) and MCP-style dicts
    carrying a ``name``. None/empty means "no scope" (unfiltered).
    """
    if not tools:
        return None
    out: list[str] = []
    for item in tools:
        name = item.get("name") if isinstance(item, dict) else item
        if isinstance(name, str) and name.strip() and name.strip() not in out:
            out.append(name.strip())
    return out or None


def allowed(name: str, allow: Optional[Iterable[str]]) -> bool:
    """True when ``name`` is visible under ``allow`` (None = everything)."""
    if allow is None:
        return True
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in allow)


def section_for_route(topic: Optional[str], leaf: Optional[str]) -> str:
    for key, spec in SECTIONS.items():
        if (topic, leaf) in spec["routes"]:
            return key
    return CORE_SECTION


def allow_for_section(section: str) -> Optional[list[str]]:
    """Allow patterns for a section; None for ``all``."""
    if section == ALL_SECTION:
        return None
    spec = SECTIONS.get(section)
    extra = list(spec["tools"]) if spec else []
    return list(core_tools()) + [t for t in extra if t not in core_tools()]


def label_for(section: str) -> str:
    if section == ALL_SECTION:
        return "All tools"
    if section == CORE_SECTION:
        return "Core"
    return str(SECTIONS.get(section, {}).get("label") or section)


# ---------------------------------------------------------------------------
# Storage — sessions_inline.tool_surfaces["scope"]
# ---------------------------------------------------------------------------


def scope_record(section: str, allow: Optional[list[str]]) -> Optional[dict[str, Any]]:
    """The ``tool_surfaces.scope`` value; None = unfiltered."""
    if allow is None:
        return None
    return {"section": section, "allow": list(allow)}


def session_scope(session_id: Optional[str]) -> Optional[dict[str, Any]]:
    """``{"section", "allow"}`` for a scoped session, else None. Never raises."""
    if not session_id:
        return None
    from okuro.mcp.external_servers import _load_surfaces

    data = _load_surfaces(session_id)
    scope = data.get("scope")
    if not isinstance(scope, dict) or not isinstance(scope.get("allow"), list):
        return None
    return {
        "section": str(scope.get("section") or CORE_SECTION),
        "allow": [str(p) for p in scope["allow"]],
    }


def session_allow(session_id: Optional[str]) -> Optional[list[str]]:
    scope = session_scope(session_id)
    return scope["allow"] if scope else None


def set_session_scope(session_id: str, section: str) -> Optional[dict[str, Any]]:
    """Write a session's scope (``all`` removes it). Returns the new record."""
    if section not in SECTIONS and section not in (CORE_SECTION, ALL_SECTION):
        raise ValueError(
            f"unknown section {section!r} (have: {', '.join([*SECTIONS, CORE_SECTION, ALL_SECTION])})"
        )
    from okuro.db import get_db
    from okuro.mcp.external_servers import _load_surfaces

    record = scope_record(section, allow_for_section(section))
    data = _load_surfaces(session_id)
    if record is None:
        data.pop("scope", None)
    else:
        data["scope"] = record
    db = get_db()
    with db.write():
        cur = db.execute(
            "UPDATE sessions_inline SET tool_surfaces = ? WHERE id = ?",
            (json.dumps(data, sort_keys=True), session_id),
        )
    if getattr(cur, "rowcount", 1) == 0:
        raise LookupError(session_id)
    return record


def scope_summary(session_id: str, tool_names: Iterable[str]) -> dict[str, Any]:
    """What the panel header shows: ``12 tools · Knowledge``."""
    scope = session_scope(session_id)
    names = sorted(tool_names)
    if scope is None:
        return {"section": ALL_SECTION, "label": label_for(ALL_SECTION), "all": True,
                "count": len(names), "tools": []}
    visible = [n for n in names if allowed(n, scope["allow"])]
    return {"section": scope["section"], "label": label_for(scope["section"]), "all": False,
            "count": len(visible), "tools": visible}


__all__ = [
    "ALL_SECTION",
    "ALWAYS_LOAD_META_KEY",
    "PANEL_UPFRONT_TOOLS",
    "CORE_SECTION",
    "SECTIONS",
    "allow_for_section",
    "allowed",
    "core_tools",
    "label_for",
    "normalize_allow",
    "scope_record",
    "scope_summary",
    "section_for_route",
    "session_allow",
    "session_scope",
    "set_session_scope",
]
