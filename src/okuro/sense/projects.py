# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Project registry — CRUD for projects table.
# index:
#   imports
#   def list_projects
#   def get_project
#   def register_project
#   def update_project
#   def update_project_agent
#   def retire_project
#   def scan_projects
#   def _detect_stack
#   def project_for_path
# AGENT_HEADER_END -->
"""Project registry — CRUD for projects table.

Ported from tm-launcher brain/projects.py.
"""

import json
import re
import os
from pathlib import Path


def list_projects(active_only: bool = True, include_provisional: bool = True) -> str:
    """List all projects.

    ``include_provisional`` defaults True to preserve prior behavior. Pass
    False on canonical surfaces (project finder, charter eligibility) to hide
    auto-registered rows — a count of what was hidden is appended so the
    quarantine is visible, never silent.
    """
    from okuro.db import get_db

    db = get_db()
    where = []
    if active_only:
        where.append("active = 1")
    if not include_provisional:
        where.append("COALESCE(provisional, 0) = 0")
    sql = "SELECT id, name, path, url, stack, port_range, roles, description, active FROM projects"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY name"

    rows = db.fetchall(sql)
    if not rows:
        return "No projects found."

    lines = []
    for r in rows:
        line = f"**{r['id']}**: {r['name']}"
        if r.get("description"):
            line += f" — {r['description']}"
        details = []
        if r.get("path"):
            details.append(f"path: {r['path']}")
        stack = json.loads(r["stack"]) if isinstance(r.get("stack"), str) else (r.get("stack") or [])
        if stack:
            details.append(f"stack: {', '.join(stack)}")
        if r.get("port_range"):
            details.append(f"ports: {r['port_range']}")
        roles = json.loads(r["roles"]) if isinstance(r.get("roles"), str) else (r.get("roles") or [])
        if roles:
            details.append(f"roles: {', '.join(roles)}")
        if details:
            line += "\n  " + " | ".join(details)
        lines.append(line)

    if not include_provisional:
        clause = "active = 1 AND " if active_only else ""
        hidden = db.fetchone(
            f"SELECT COUNT(*) AS n FROM projects WHERE {clause}COALESCE(provisional, 0) = 1"
        )
        n = hidden["n"] if hidden else 0
        if n:
            lines.append(f"\n_({n} provisional/auto-registered hidden — list with include_provisional=true)_")

    return "\n".join(lines)


# Width of one Learnings pointer's body excerpt (chars). Same order as the
# system memory pointers (sections._POINTER_BODY_SYSTEM): enough to judge
# whether to open it, the handle carries the rest.
LEARNING_POINTER_CHARS = 80
LEARNINGS_POINTER_HEADING = (
    "### Learnings (pointers — open with `read_memory(memory_id='<→handle>')`)"
)


#: Subagent charter: the charter's first paragraph (its purpose statement), cut
#: here, plus a pointer to the full text. MEASURED 2026-10-08: the okuro-produce
#: charter was 7,943 of a 14,549-char project section — re-read on each of the
#: 42-60 API calls of a subagent spawn.
CHARTER_LEAD_MAX_CHARS = 600
CHARTER_POINTER_MARK = "full charter on demand:"


def render_charter(pid: str, charter: str | None, mode: str = "full") -> list[str]:
    """The ``### Charter`` block as lines; [] when there is no charter.

    ``mode="full"`` (every human/direct caller) renders it whole, as before.
    ``mode="lead"`` (the subagent slice) renders the first paragraph — every
    charter opens with what the project is FOR, the line that steers a
    judgement call — and a pointer to ``get_project_charter``. A charter no
    longer than its lead renders whole: there is nothing to point at.
    """
    text = (charter or "").strip()
    if not text:
        return []
    lines = ["### Charter"]
    if mode != "lead":
        return lines + [text]
    lead = next((p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()), "")
    if len(lead) > CHARTER_LEAD_MAX_CHARS:
        lead = lead[:CHARTER_LEAD_MAX_CHARS - 1].rstrip() + "…"
    if lead == text:
        return lines + [text]
    return lines + [
        lead,
        f"_Lead only ({len(lead):,} of {len(text):,} chars) — {CHARTER_POINTER_MARK} "
        f"`get_project_charter(slug='{pid}')`_",
    ]


def get_project(slug_or_path: str, learnings: str = "full",
                charter: str = "full") -> str | None:
    """Get project details including project-scoped memories.

    ``learnings`` picks how the project's top-10 memories render:
      * ``"full"`` (default, every human/direct caller) — topic + body cut at
        500 chars, exactly as before;
      * ``"pointers"`` — one line per memory, ``[topic] <first ~80 chars>
        →<8-char handle>``. For a headless dispatched subagent that re-reads
        its packet on every call: the same 10 memories stay visible, bodies
        come on demand, and the handle makes each one openable by id (the
        full form carries no id, so a body cut at 500 chars was reachable
        only by guessing a semantic query).
    """
    from okuro.db import get_db

    db = get_db()

    row = db.fetchone(
        "SELECT id, name, path, url, stack, port_range, roles, description, charter, kind "
        "FROM projects WHERE id = ? AND active = 1",
        (slug_or_path,),
    )
    if not row:
        row = db.fetchone(
            "SELECT id, name, path, url, stack, port_range, roles, description, charter, kind "
            "FROM projects WHERE path = ? AND active = 1",
            (slug_or_path,),
        )
    if not row:
        return None

    pid = row["id"]
    lines = [f"## {row['name']} ({pid})"]
    if row.get("description"):
        lines.append(row["description"])
    lines.append("")
    if row.get("kind"):
        lines.append(f"- **Kind:** {row['kind']}")
    # `unknown/<slug>` is the sentinel progress.py:97 writes when auto-
    # registration cannot infer a directory — 52 of 106 rows hold it. Rendering
    # it as `- **Path:** unknown/northwind` states a placeholder as a fact, and
    # an agent that reads a Path acts on it: it cds there, greps there, and
    # reports the absence as a finding. Say "no directory" or say nothing.
    from okuro.sense.overview import _path_is_real

    if _path_is_real(row.get("path")):
        lines.append(f"- **Path:** {row['path']}")
    else:
        lines.append(
            "- **Path:** none — this project has no directory. "
            "Do not cd, search or write anywhere on its behalf."
        )
    if row.get("url"):
        lines.append(f"- **URL:** {row['url']}")
    stack = json.loads(row["stack"]) if isinstance(row.get("stack"), str) else (row.get("stack") or [])
    if stack:
        lines.append(f"- **Stack:** {', '.join(stack)}")

    # Charter — the per-project sub-bootstrap: compact, human-authored
    # doctrine (architecture, core job, axioms). Rendered high (right after
    # the identity fields, before churn-y learnings) so it anchors the
    # agent's model of the project before task-specific noise.
    charter_lines = render_charter(pid, row.get("charter"), charter)
    if charter_lines:
        lines.append("")
        lines.extend(charter_lines)

    # Project-scoped memories
    memories = db.fetchall(
        "SELECT id, topic, content, confidence, authority, owner_quote, quote_status FROM agent_memory "
        "WHERE project = ? AND confidence > 0.3 "
        "ORDER BY confidence DESC, created_at DESC LIMIT 10",
        (pid,),
    )
    from okuro.sense.provenance import POINTER_QUOTE_MAX as _POINTER_QUOTE_MAX, label as _prov_label

    if memories and learnings == "pointers":
        lines.append("")
        lines.append(LEARNINGS_POINTER_HEADING)
        for m in memories:
            body = " ".join((m["content"] or "").split())
            if len(body) > LEARNING_POINTER_CHARS:
                body = body[:LEARNING_POINTER_CHARS - 1].rstrip() + "…"
            mid = (m.get("id") or "")[:8]
            handle = f" →{mid}" if mid else ""
            prov = _prov_label(m.get("authority"), m.get("owner_quote"), m.get("quote_status"),
                               quote_max=_POINTER_QUOTE_MAX)
            lines.append(f"- [{m['topic']}] {body}{handle} · {prov}")
    elif memories:
        lines.append("")
        lines.append("### Learnings")
        for m in memories:
            content = m['content']
            if len(content) > 500:
                content = content[:500] + "..."
            prov = _prov_label(m.get("authority"), m.get("owner_quote"), m.get("quote_status"))
            lines.append(f"- [{m['topic']}] {content} · {prov}")

    # Last progress
    progress = db.fetchone(
        "SELECT agent, status, summary, next_steps, blockers, branch, updated_at "
        "FROM progress WHERE project = ? ORDER BY updated_at DESC LIMIT 1",
        (pid,),
    )
    if progress:
        lines.append("")
        lines.append(f"### Last Progress ({progress['agent']}, {progress.get('updated_at', '?')})")
        lines.append(f"Status: {progress['status']} — {progress['summary']}")
        if progress.get("next_steps"):
            lines.append(f"Next: {progress['next_steps']}")
        if progress.get("blockers"):
            lines.append(f"Blocked: {progress['blockers']}")
        if progress.get("branch"):
            lines.append(f"Branch: {progress['branch']}")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Write-surface classification
# ---------------------------------------------------------------------------
#
# THE CLASS THIS GUARDS AGAINST: a `projects` column exists in the schema, real
# consumers read it, and no write surface can set it — so the feature ships
# unreachable and every call that tries looks like it worked.
#
#   observes_path (migration 131) shipped exactly that way. It was settable
#   only by raw SQL until it was added to the allowlist below, because
#   update_project used to IGNORE any field it did not recognise: adding a
#   column and forgetting this set produced a successful-looking no-op.
#
#   design_profile (migration 069) WAS in that state for its whole life — read
#   at bootstrap/sections.py and status.py, written by nothing in src/, so it
#   was NULL on every row it ever had. Migration 149 drops it (2026-09-12, on
#   the owner's ruling) and both readers are gone with it; a column no writer can
#   reach is not a column, it is a comment in the schema.
#
# The silent drop is what made the failure invisible, so update_project now
# RAISES on an unrecognised field, and the three sets below partition EVERY
# column of the table. tests/sense/test_project_mutation_surface.py asserts
# that partition against PRAGMA table_info, so a column added by a future
# migration fails a test until somebody classifies it — the same "surface it as
# unclassified and exclude it until decided" stance sense/envelope.py takes for
# an unclassified table.

#: Columns ``update_project`` will write for an IN-PROCESS caller. Wider than
#: the agent surface: ``charter`` lives here because set_project_charter (the
#: validated, single-purpose tool that owns it) writes through this function,
#: and ``path``/``active``/``provisional`` because lifecycle code legitimately
#: sets them.
VALID_FIELDS = {"name", "path", "observes_path", "url", "stack", "port_range",
                "roles", "description", "active", "charter", "kind",
                "provisional"}

#: Columns an AGENT may set through the MCP surface. Every one of these is
#: read only for DISPLAY, or — for observes_path — by exactly one consumer
#: that cannot confer ownership.
AGENT_SETTABLE = {
    "observes_path",  # many-to-one; read ONLY by status.py::_repo_activity
    "name",           # display label; `id` is the primary key, not this
    "description",    # free text, rendered by list_projects / get_project
    "kind",           # classification label (migration 092), display only
    "stack",          # list, display only
    "port_range",     # display only
    "url",            # display only
}

#: Columns deliberately kept OFF the agent surface, each with the reason a
#: reader needs to disagree with the decision. A smaller correct surface beats
#: a complete dangerous one.
AGENT_REFUSED = {
    "path": (
        "OWNERSHIP — one-to-one, read by 12 sites including cortex root "
        "registration (cortex/roots.py) and session->project resolution "
        "(sense/commitments.py). Re-pointing it silently moves a cortex root "
        "or captures another project's sessions. Set observes_path instead to "
        "give a project a git signal without claiming the tree."
    ),
    "active": (
        "LIFECYCLE — the removal tombstone. Every writer sets it together with "
        "`indexed` (repos/lifecycle.py:770, corpus/lifecycle.py:572, "
        "sense/subjects.py:458); setting it alone desyncs the pair."
    ),
    "indexed": (
        "DERIVED — asserts this path IS a registered cortex root. Owned by "
        "cortex/roots.py (register/unregister). Setting it by hand claims a "
        "root that was never registered, or orphans one that was."
    ),
    "provisional": (
        "QUARANTINE — migration 093 flags auto-registered rows. It is cleared "
        "BY the curation signal in update_project when a human-meaningful "
        "`path` is set. Letting an agent clear its own row defeats the "
        "quarantine it exists to impose."
    ),
    "roles": (
        "INSTRUCTION CHANNEL, not data — bootstrap/assembler.py:218 reads it "
        "to pick the expert role injected into EVERY future session for this "
        "project. An agent writing it would author its own operating context."
    ),
    "charter": (
        "OWNED BY set_project_charter, which is the validated single-purpose "
        "tool for it. Two write paths for one field is how they drift."
    ),
}

#: Columns no write surface should ever expose: identity and timestamps.
SYSTEM_MANAGED = {"id", "created_at", "updated_at"}


#: Fields ``register_project`` accepts at creation. Deliberately the DISPLAY
#: fields only — the same set ``update_project`` exposes minus the two path
#: columns, because a slug being registered has no verified tree yet and
#: ``path`` is UNIQUE-indexed (migration 131): a bad guess here steals another
#: project's session resolution. Set paths afterwards via ``update_project``.
REGISTER_FIELDS = {"name", "kind", "description", "url", "port_range", "stack"}


def insert_project_row(db, slug: str, **fields) -> dict:
    """INSERT a project row and DO NOT COMMIT — the shared writer.

    Split out because the two callers own different transaction boundaries:
    ``register_project`` commits, while ``envelope._ensure_registered`` runs
    inside the envelope's ``db.write()`` block, where committing early would
    break the atomicity that lets a failed re-file leave nothing half-done.
    One INSERT, two boundaries — not two INSERTs that drift.

    Assumes the caller already checked the row is absent.
    """
    cols = ["id", "name", "active"]
    values: list = [slug, fields.get("name") or slug, 1]

    # provisional exists from migration 093; guard so a pre-093 store still works.
    table_cols = {c["name"] for c in db.fetchall("PRAGMA table_info(projects)")}
    if "provisional" in table_cols:
        cols.append("provisional")
        values.append(1)

    for key in ("kind", "description", "url", "port_range", "stack"):
        if key not in fields or fields[key] is None:
            continue
        value = fields[key]
        cols.append(key)
        values.append(json.dumps(value) if key == "stack" and isinstance(value, list) else value)

    placeholders = ", ".join("?" for _ in cols)
    db.execute(
        f"INSERT INTO projects ({', '.join(cols)}) VALUES ({placeholders})",
        tuple(values),
    )
    return {
        "action": "created",
        "provisional": "provisional" in table_cols,
        "note": (
            "Registered provisional=1 (migration 093) — quarantined until a "
            "human-meaningful path is set via update_project."
            if "provisional" in table_cols
            else "Registered (pre-093 store, no provisional column)."
        ),
    }


def register_project(slug: str, **fields) -> dict:
    """Create a project row for ``slug``. IDEMPOTENT — the missing writer.

    Until this existed there was NO way to register a project: no MCP tool
    created one, ``update_project`` only updates, ``scan_projects`` walks
    directories so it cannot reach a pathless slug, and the fix named in
    ``envelope._ensure_registered``'s own error text (``okuro cortex add
    <path> --slug``) needs a path. ``project_envelope`` looked like the path
    but registers inside its apply block, which a slug whose rows are ALREADY
    tagged never reaches — exactly the orphan case. That gap is how orphan
    slugs and provisional rows accumulated: the only working route was calling
    a private function from a shell, which no agent finds.

    Rows are created ``provisional=1`` (migration 093). That is not a
    formality — quarantine is the whole reason this is safe to expose. A
    caller cannot clear it here, and ``update_project`` clears it only via the
    curation signal, when a human-meaningful ``path`` is set.

    Returns a dict with ``created`` False when the row already existed, so a
    caller can tell registration from a no-op. Never raises on re-registration
    and never overwrites an existing row's fields — that is ``update_project``.
    """
    from okuro.db import get_db

    slug = (slug or "").strip()
    if not slug:
        raise ValueError("register_project needs a non-empty slug.")

    unknown = set(fields) - REGISTER_FIELDS
    if unknown:
        raise ValueError(
            f"register_project cannot write at creation: {', '.join(sorted(unknown))}. "
            f"Writable here: {', '.join(sorted(REGISTER_FIELDS))}. "
            "`path`/`observes_path` are deliberately excluded — set them with "
            "update_project once the tree is known, so a guess cannot claim a "
            "UNIQUE-indexed path another project owns. `charter` belongs to "
            "set_project_charter; `provisional`/`active`/`indexed`/`roles` "
            "are lifecycle or instruction channels."
        )

    db = get_db()
    existing = db.fetchone("SELECT id FROM projects WHERE id = ?", (slug,))
    if existing:
        return {
            "slug": slug,
            "created": False,
            "action": "pre-existing",
            "note": (
                f"'{slug}' is already registered — nothing written. Change fields "
                "with update_project."
            ),
        }

    result = insert_project_row(db, slug, **fields)
    db.conn.commit()
    return {"slug": slug, "created": True, **result}


def update_project(slug: str, **fields) -> str:
    """Update project fields — the IN-PROCESS write surface.

    Raises ValueError on a field this function cannot write, rather than
    dropping it. See the class comment above VALID_FIELDS: the silent drop is
    precisely how a new column ships unreachable while every call reports
    success. Agent callers want ``update_project_agent``, which is narrower.
    """
    from okuro.db import get_db

    db = get_db()
    unknown = set(fields) - VALID_FIELDS
    if unknown:
        raise ValueError(
            f"update_project cannot write: {', '.join(sorted(unknown))}. "
            "Dropping unrecognised fields silently is how projects.observes_path "
            "shipped unreachable (migration 131) — so this raises instead. "
            f"Writable here: {', '.join(sorted(VALID_FIELDS))}."
        )

    # `path` is OWNERSHIP (one-to-one, unique-indexed since migration 131);
    # `observes_path` is OBSERVATION (many-to-one, read only by
    # status.py::_repo_activity). Both are settable here; only `path` carries
    # the curation signal below, because watching a tree is not owning one.
    set_parts = []
    values = []
    for key, value in fields.items():
        set_parts.append(f"{key} = ?")
        if key in ("stack", "roles") and isinstance(value, list):
            values.append(json.dumps(value))
        else:
            values.append(value)

    if not set_parts:
        return "No valid fields to update."

    # Curation signal: setting a concrete (non-`unknown/*`) path promotes an
    # auto-registered row out of quarantine — unless provisional was set
    # explicitly in this same call.
    if "provisional" not in fields:
        path_val = fields.get("path")
        if path_val and not str(path_val).startswith("unknown/"):
            set_parts.append("provisional = 0")

    set_parts.append("updated_at = datetime('now')")
    values.append(slug)

    db.execute(f"UPDATE projects SET {', '.join(set_parts)} WHERE id = ?", tuple(values))
    db.conn.commit()
    return f"Project {slug} updated."


def update_project_agent(slug: str, **fields) -> str:
    """Agent-facing project mutation — the consent boundary for the MCP tool.

    Deliberately NARROWER than ``update_project``. The MCP tool's input schema
    already declares only AGENT_SETTABLE fields, but a JSON Schema without
    ``additionalProperties: false`` does not reject extra keys, so the schema
    is documentation and THIS is the gate. Enforcing here rather than in the
    handler also keeps the refusal reasons next to the allowlist that
    qualifies them, and means a second handler cannot route around it.

    Refusals raise with the reason, so an agent that tries to set `path` learns
    that observation exists — a silent drop would just look like it worked.
    """
    if not fields:
        return "No fields to update."

    for key in fields:
        if key in AGENT_REFUSED:
            raise ValueError(f"refused — `{key}`: {AGENT_REFUSED[key]}")
        if key in SYSTEM_MANAGED:
            raise ValueError(
                f"refused — `{key}` is system-managed (identity/timestamps)."
            )
        if key not in AGENT_SETTABLE:
            raise ValueError(
                f"unknown field `{key}`. Agent-settable: "
                f"{', '.join(sorted(AGENT_SETTABLE))}."
            )

    from okuro.db import get_db

    db = get_db()
    if not db.fetchone("SELECT id FROM projects WHERE id = ?", (slug,)):
        return f"No such project: {slug}"
    return update_project(slug, **fields)


# Tables whose project-tagged rows are the index itself, not knowledge. They
# are reclaimed by retirement, never a reason to refuse it.
_INDEX_TABLE_PREFIXES = ("cortex_", "vec_cortex")


def retire_project(slug: str, *, force: bool = False, dry_run: bool = False) -> dict:
    """Retire a project on BOTH axes and retract its cortex index.

    The lifecycle path for a local root that should never have been a project
    (an agent-registered vendor tree, a test fixture). ``deactivate_root``
    is the wrong tool for that: it stops scanning only, so the project keeps
    resolving in bootstraps and its docs keep answering searches.

    Sets ``active = 0`` and ``indexed = 0`` (agents stop seeing it, cortex
    stops scanning it), then tombstones every live doc of the project that no
    other configured root covers. Nothing on disk is touched; the row stays,
    so ``okuro cortex add <path>`` brings it back.

    Refuses when an ACTIVE project owns rows outside the index — memories,
    progress, artifacts, sessions. Retiring hides all of them from every
    bootstrap (the 2026-07-13 amnesia), so that takes ``force=True`` after a
    human has looked at the returned ``tagged`` counts.
    """
    from okuro.cortex.reclaim import (
        count_live_docs,
        find_unregistered_live_docs,
        reconcile_unregistered,
    )
    from okuro.db import get_db
    from okuro.sense.subjects import _project_tag_tables, _tag_counts

    db = get_db()
    row = db.fetchone(
        "SELECT id, active, indexed FROM projects WHERE id = ?", (slug,)
    )
    if not row:
        return {"slug": slug, "action": "not_found"}

    counts = _tag_counts(db, _project_tag_tables(db), slug)
    tagged = {
        t: n for t, n in counts.items() if not t.startswith(_INDEX_TABLE_PREFIXES)
    }
    result = {
        "slug": slug,
        "was": {"active": row["active"], "indexed": row["indexed"]},
        "tagged": tagged,
    }
    # Only a flip from active=1 hides anything; an already-hidden project
    # (a removed managed repo, an old fixture) loses nothing by retiring.
    if tagged and row["active"] and not force:
        result["action"] = "refused"
        result["reason"] = (
            f"{slug} owns {sum(tagged.values())} row(s) outside the index "
            f"({', '.join(f'{t}={n}' for t, n in sorted(tagged.items()))}). "
            "Retiring hides them from every bootstrap — re-run with force once "
            "that is intended."
        )
        return result

    if dry_run:
        # The flags have not flipped yet, so the project's own root still
        # covers its docs; measure against the configuration as it WILL be.
        from okuro.cortex.reclaim import configured_root_paths

        own = db.fetchone("SELECT path FROM projects WHERE id = ?", (slug,))["path"]
        roots = [
            p for p in (configured_root_paths(db) or [])
            if not own or (str(p) != os.path.normpath(own)
                           and str(p) != str(Path(own).resolve(strict=False)))
        ]
        result["action"] = "dry_run"
        result["docs_to_tombstone"] = count_live_docs(
            db, find_unregistered_live_docs(db, roots, project=slug)
        )
        return result

    db.execute(
        "UPDATE projects SET active = 0, indexed = 0, updated_at = datetime('now') "
        "WHERE id = ?",
        (slug,),
    )
    db.conn.commit()
    result["reclaimed"] = reconcile_unregistered(db, project=slug)
    result["action"] = "retired"
    return result


def get_project_charter(slug: str) -> str | None:
    """Return the RAW charter text for a project (None if unset).

    Distinct from get_project (which renders the charter inside a markdown
    packet with learnings/progress): this returns just the charter body so
    an agent can round-trip it — fetch, edit, set_project_charter — without
    scraping it back out of the rendered section.
    """
    from okuro.db import get_db

    db = get_db()
    row = db.fetchone(
        "SELECT charter FROM projects WHERE id = ? AND active = 1", (slug,)
    )
    if not row:
        return None
    return row.get("charter")


def set_project_charter(slug: str, charter: str) -> str:
    """Set/replace a project's charter (the sub-bootstrap knowledge payload).

    Safe, single-purpose write surface: touches ONLY the charter column, never
    path/active/roles. Stamps updated_at (via update_project) so charter
    freshness is observable. Authoring flow: charter-scribe drafts → human
    approves → set_project_charter.
    """
    from okuro.db import get_db

    db = get_db()
    exists = db.fetchone("SELECT id FROM projects WHERE id = ?", (slug,))
    if not exists:
        return f"No such project: {slug}"
    return update_project(slug, charter=charter)


def scan_projects(root_dir: str = None) -> str:
    """Auto-detect projects from a directory."""
    from okuro.db import get_db

    if not root_dir:
        root_dir = str(Path.home())

    db = get_db()
    found = []

    # Look for directories with pyproject.toml, package.json, etc.
    root = Path(root_dir)
    if not root.is_dir():
        return f"Directory not found: {root_dir}"

    for entry in sorted(root.iterdir()):
        if not entry.is_dir() or entry.name.startswith("."):
            continue

        slug = entry.name.lower().replace(" ", "-")
        stack = _detect_stack(str(entry))

        existing = db.fetchone("SELECT id FROM projects WHERE id = ?", (slug,))
        if existing:
            found.append(f"{slug} (exists)")
            continue

        db.execute(
            "INSERT OR IGNORE INTO projects (id, name, path, stack, active) VALUES (?, ?, ?, ?, 1)",
            (slug, entry.name, str(entry), json.dumps(stack)),
        )
        found.append(f"{slug} (new)")

    db.conn.commit()
    return f"Scanned: {', '.join(found)}" if found else "No projects found."


def _detect_stack(project_path: str) -> list[str]:
    """Detect project stack from files."""
    stack = []
    p = Path(project_path)
    if (p / "package.json").exists():
        stack.append("node.js")
        try:
            pkg = json.loads((p / "package.json").read_text())
            deps = {**pkg.get("dependencies", {}), **pkg.get("devDependencies", {})}
            if "next" in deps:
                stack.append("next.js")
            if "react" in deps:
                stack.append("react")
            if "tailwindcss" in deps:
                stack.append("tailwind")
        except Exception:
            pass
    if (p / "pyproject.toml").exists() or (p / "setup.py").exists():
        stack.append("python")
    if (p / "Cargo.toml").exists():
        stack.append("rust")
    if (p / "docker-compose.yml").exists() or (p / "docker-compose.yaml").exists():
        stack.append("docker")
    return stack or ["unknown"]


# ── which project owns a path ──────────────────────────────────────────


def project_for_path(path: str | None, projects: list[dict] | None = None,
                     db=None) -> str | None:
    """The registered project that OWNS ``path``, or None — THE one resolver.

    The project whose own ``projects.path`` equals ``path`` or is its longest
    ancestor wins: a task working in ``<repo>/src/x`` belongs to the repo's
    project. Owner ruling 2026-10-29 unified three copies on this rule; the two
    older ones matched the path exactly, which resolved 7 of 31 live task
    paths, this rule 27 of 32.

    Two things it never does, both measured:

    * ``observes_path`` is never read. Watching a tree is not owning it — an
      observer must not capture work in the owner's tree (migration 131,
      tests/sense/test_project_path_ownership.py) — and as a fallback for
      unowned trees it resolved zero extra task paths.
    * A project registered AT the home directory or an ancestor of it owns that
      exact path only, never by prefix. A provisional row whose id and path
      are the home directory exists; by prefix it would have "owned" 8 task
      paths (other repos, the Desktop, okuro's own task dirs) — a guess
      posing as a fact.

    Active and inactive projects both count: ownership does not lapse when a
    project goes quiet. ``projects`` may be passed (rows with ``id``, ``path``)
    to resolve many paths against one read; otherwise it is read from ``db``
    (default: the okuro DB). Never raises on a bad row.
    """
    if not path:
        return None
    if projects is None:
        if db is None:
            from okuro.db import get_db

            db = get_db()
        projects = db.fetchall("SELECT id, path FROM projects") or []
    target = os.path.normpath(str(path))
    home = os.path.normpath(os.path.expanduser("~"))
    best_id, best_len = None, -1
    for p in projects:
        root = p.get("path") if isinstance(p, dict) else None
        if not root or not os.path.isabs(str(root)):
            continue        # "unknown/<slug>" placeholders own nothing
        root = os.path.normpath(str(root))
        if target == root:
            hit = len(root)
        elif target.startswith(root.rstrip(os.sep) + os.sep) and not _too_broad(root, home):
            hit = len(root)
        else:
            continue
        if hit > best_len:
            best_id, best_len = p["id"], hit
    return best_id


def _too_broad(root: str, home: str) -> bool:
    """A root that is the home directory or one of its ancestors ("/", "/home")."""
    return root == home or home.startswith(root.rstrip(os.sep) + os.sep) or root == os.sep
