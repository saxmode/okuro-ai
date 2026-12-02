# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Does a subtask's own description say it will write files? One reader, three consumers.
# index:
#   def has_write_intent
#   def declared_paths
#   def undeclared_write_intent | def governed_job_step
#   def is_build_shaped_role
#   def writes_outside_workspace
# AGENT_HEADER_END -->
"""A subtask that says it will change files, and declares none.

Measured live 2026-08-01 (task-20260801-184809): the decomposer wrote
"normalize shebang lines by adding '#!/usr/bin/env bash' to any script missing
one" into a subtask's OWN description, then scored it ``risk: LOW`` with
``outputs: []`` and ``target_paths: []``. Nothing checked the declaration
against the description. Consequences, in order:

  * the blast-radius approval gate reads DECLARED outputs, and is only
    consulted at risk MED/HIGH — a LOW score skips it entirely;
  * fast-track requires every subtask in the phase to be LOW, so the same
    score also skipped the LLM critic (both rounds published in ~2 ms, zero
    findings);
  * eight files were rewritten outside any task workspace, and the subtask
    finished ``status: done`` with ``review_state: not_reviewed``.

Three tasks in one day under-declared this way, and none of them involved a
lying subagent — the DECOMPOSER did it, which is why the fix belongs at plan
time rather than in the dispatcher or the reviewer.

The heuristic is deliberately conservative: a write VERB *and* a file/path
NOUN. "Summarize the naming conventions used by shell scripts" has the noun
and no verb, and must not trip; "write a report" has the verb and no file
noun, and must not trip either. What must trip is a description that names an
edit and a thing on disk in the same breath.

Consumers: the decomposer (plan validation + risk floor), and the reviewer
pipeline (fast-track eligibility). Kept in its own module with no heavy imports
so both can read it without pulling the LLM bridge in — the alternative, which
this replaces, was the same tuple copied into two files with a note asking the
next reader to keep them in sync.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Optional

# Verbs that change something on disk. "create" and "generate" are here because
# a subtask that creates a file still has to say where.
WRITE_INTENT_VERBS = (
    "edit", "edits", "editing",
    "normalize", "normalizes", "normalizing", "normalise", "normalising",
    "fix", "fixes", "fixing",
    "write", "writes", "writing",
    "save", "saves", "saving",
    "delete", "deletes", "deleting",
    "remove", "removes", "removing",
    "rename", "renames", "renaming",
    "modify", "modifies", "modifying",
    "update", "updates", "updating",
    "patch", "patches", "patching",
    "replace", "replaces", "replacing",
    "rewrite", "rewrites", "rewriting",
    "refactor", "refactors", "refactoring",
    "create", "creates", "creating",
    "generate", "generates", "generating",
    "append", "appends", "appending",
    "move", "moves", "moving",
    "copy", "copies", "copying",
    "chmod", "touch", "migrate", "migrates", "migrating",
    "tidy", "tidies", "tidying",
    "clean", "cleans", "cleaning",
    "format", "formats", "formatting",
    "add", "adds", "adding",
    "install", "installs", "installing",
)

# Things that live on disk. A verb alone is not intent — "write a summary" is
# every research subtask ever.
FILE_NOUNS = (
    "file", "files", "script", "scripts", "path", "paths",
    "directory", "directories", "folder", "folders",
    "config", "configs", "configuration", "configurations",
    "repo", "repos", "repository", "repositories",
    # "source" is deliberately ABSENT: "a working source URL per claim" is
    # research phrasing, and pairing it with the verb "write" made every
    # sourced-report subtask read as a file mutation. "source file" / "source
    # code" still trip via "file" and "codebase".
    "codebase", "module", "modules",
    "line", "lines", "shebang", "shebangs",
    "dotfile", "dotfiles", "manifest", "manifests",
    "yaml", "yml", "json", "toml", "sql", "css", "html",
)

# A verb glued into a name by a hyphen is part of the name, not an action:
# the picture-editing mode is called "i2i-edit" (MEASURED 2026-10-15, two
# re-plans of task-20261015-114946 refused for "Quick test batch for t2i and
# i2i-edit ...").
_VERB_RE = re.compile(
    r"(?<![\w-])(" + "|".join(re.escape(v) for v in WRITE_INTENT_VERBS) + r")(?![\w-])",
    re.IGNORECASE,
)
_NOUN_RE = re.compile(
    r"\b(" + "|".join(re.escape(n) for n in FILE_NOUNS) + r")\b",
    re.IGNORECASE,
)
# An explicit path or extension is a file noun by itself — "tidy up
# /etc/caddy/Caddyfile" names no noun from the list above.
# An extension follows a name and starts with a letter: "notes.json" is a
# file, "version 8.2" is not (the same refusal read ".2" as one).
_PATH_RE = re.compile(r"(^|\s)(/|~/|\./)\S|(?<=[A-Za-z0-9_])\.[A-Za-z]\w{0,3}\b")


def has_write_intent(description: Any) -> bool:
    """True when this description says it will change something on disk."""
    text = str(description or "")
    if not text.strip():
        return False
    if not _VERB_RE.search(text):
        return False
    return bool(_NOUN_RE.search(text) or _PATH_RE.search(text))


def declared_paths(subtask: Any) -> list[str]:
    """``outputs`` + ``target_paths``, from a dict or a Subtask object."""
    out: list[str] = []
    for key in ("outputs", "target_paths"):
        if isinstance(subtask, dict):
            src = subtask.get(key)
        else:
            src = getattr(subtask, key, None)
        if isinstance(src, (list, tuple)):
            out.extend(str(x).strip() for x in src
                       if isinstance(x, str) and x.strip())
    return out


def undeclared_write_intent(subtask: Any) -> bool:
    """The defect: says it will write, declares nothing it will write to.

    A job step of a governed work kind (jobs.kinds.governed_work_kind: a pull,
    a test batch, a service install) runs okuro's own code on validated args,
    no agent: its writes are the kind's, and the owner's invariants guard
    them. Its description is a label, never an edit an agent will make."""
    if governed_job_step(subtask):
        return False
    description = (subtask.get("description") if isinstance(subtask, dict)
                   else getattr(subtask, "description", ""))
    return has_write_intent(description) and not declared_paths(subtask)


def governed_job_step(subtask: Any) -> bool:
    """True for a job step whose kind runs okuro's own code (no agent)."""
    job = (subtask.get("job") if isinstance(subtask, dict)
           else getattr(subtask, "job", None))
    if not isinstance(job, dict) or not job.get("kind"):
        return False
    from okuro.jobs.kinds import governed_work_kind

    return governed_work_kind(str(job["kind"]))


# Roles whose work is file-producing. One tuple: the decomposer's P5.7
# warning, the engine's finalize advisory and the blast-radius decision below
# used to carry two copies of it.
BUILD_SHAPED_ROLE_HINTS = (
    "engineer", "developer", "frontend", "backend", "fullstack",
    "designer", "writer", "author", "builder", "implementer",
)


def is_build_shaped_role(role: Any) -> bool:
    """True when a role implies file-producing work."""
    r = str(role or "").lower()
    return bool(r) and any(h in r for h in BUILD_SHAPED_ROLE_HINTS)


def writes_outside_workspace(subtask: Any, task: Any, tasks_dir: Any, *,
                             max_parallel: Optional[int] = None) -> bool:
    """P2.2 — does this subtask write anything outside its own task folder?

    BLAST RADIUS, the one definition of "risky write" (R1/R11). The approval
    gate, the dispatch-time risk floor and fast-track all ask this; the
    planner cannot (it does not know the task folder), which is why the
    plan-time floor only catches UNDECLARED writes.

    A subtask that declares nothing is ambiguous: normal for a researcher, a
    plan defect for an engineer — the role shape breaks the tie. Relative
    paths resolve where the subagent runs: its worktree of the project when
    one is used, else its task folder. ``max_parallel=None`` (a caller that
    cannot know) assumes the project whenever one is set — the cautious
    reading. Returns True when a human gate / full review should be kept.
    """
    declared = declared_paths(subtask)
    if not declared:
        return is_build_shaped_role(getattr(subtask, "role", "")
                                    if not isinstance(subtask, dict)
                                    else subtask.get("role"))
    if tasks_dir is None:
        return True                       # cannot place the workspace: ask
    workspace = (Path(tasks_dir) / str(getattr(task, "id", ""))).resolve()
    project_path = str(getattr(task, "project_path", "") or "").strip()
    if max_parallel is None:
        in_project = bool(project_path)
    else:
        try:
            from okuro.orchestrator.worktree import should_use_worktree
            in_project = bool(project_path) and should_use_worktree(
                project_path, max_parallel)
        except Exception:
            in_project = False
    base = Path(project_path) if in_project else workspace
    for raw in declared:
        candidate = Path(raw)
        if not candidate.is_absolute():
            candidate = base / candidate
        try:
            resolved = candidate.resolve()
        except OSError:
            return True                   # unresolvable: treat as outside
        if resolved != workspace and workspace not in resolved.parents:
            return True
    return False


__all__ = [
    "BUILD_SHAPED_ROLE_HINTS",
    "FILE_NOUNS",
    "WRITE_INTENT_VERBS",
    "declared_paths",
    "has_write_intent",
    "is_build_shaped_role",
    "undeclared_write_intent",
    "writes_outside_workspace",
]
