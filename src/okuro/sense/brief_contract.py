# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The ONE definition of a subagent brief: labelled fields per kind, the fill-in template, and the check a
#   pre-spawn gate runs (missing fields, field problems, truncation signs). Provider-neutral core.
# index:
#   KINDS
#   COMMON_FIELDS
#   KIND_FIELDS
#   REPO_FIELDS
#   VERDICTS
#   EXEMPT_AGENT_TYPES
#   ESCAPE_MARK
#   def parse_fields
#   def items
#   def truncation_signs
#   class BriefCheck
#   def _real_load_problems (disaster guard P1) / def _owner_ok_problems (P2)
#   def check_brief
#   def brief_units
#   def render_fields
#   def render_template
#   def is_exempt
#   def gate_spawn
# AGENT_HEADER_END -->
"""Subagent brief contract: one format going IN to every work subagent.

Why it exists (owner decision 2026-11-24, lessons 80 413 75 782 281 247 627 169 564, report 35e8bd84): nine mined
lessons asked for the same thing from nine angles, and the owner chose to build them as ONE brief format plus ONE
pre-spawn check. Before this module, only okuro's orchestrator checked its own briefs (ORCH-BRIEF-COMPLETE); the
Claude Code Agent tool, which carried 79% of the evidence sessions, had no check at all.

THE FORMAT. A brief is plain text with labelled ``FIELD:`` lines. Every brief carries the COMMON fields; a KIND adds
its own; a brief that changes files in a repo adds the REPO fields (ORCH-BRIEF-COMPLETE). ``UNITS`` is optional: when
present, the closeout must answer with one status line per unit (lesson 182, checked in ``okuro.sense.closeout``).

PROVIDER-NEUTRAL. Nothing here knows a hook payload. ``gate_spawn`` takes the prompt text, the agent type and the
session id; each provider's hook (today: Claude Code's PreToolUse on the Agent tool, providers/claude.py) only
extracts those three and maps the verdict onto its own deny contract.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from dataclasses import dataclass, field

#: What a brief can ask for. ``build`` and ``fix`` change files in a repo, so they always need the REPO fields.
KINDS: tuple[str, ...] = ("build", "fix", "review", "design", "verify", "research")
#: Every brief, every kind.
COMMON_FIELDS: tuple[str, ...] = (
    "KIND", "SCOPE", "CONTEXT-ONLY", "DELIVERABLE", "DONE-WHEN", "OUT-OF-SCOPE", "INPUTS", "PREREQUISITES",
)
#: Extras per kind (lessons 281 fix, 627 review, 169 design; verify from the verifier-panel lesson 302).
KIND_FIELDS: dict[str, tuple[str, ...]] = {
    "fix": ("SYMPTOM", "REPRO"),
    "review": ("ARTIFACT", "CRITERIA", "VERDICT"),
    "design": ("UNKNOWNS",),
    "verify": ("CLAIM", "VERDICT", "ANGLES-TRIED"),
}
#: ORCH-BRIEF-COMPLETE, required when the brief targets a repo.
REPO_FIELDS: tuple[str, ...] = ("REPO", "BRANCH", "COMMITS", "CLOSE-OUT")
REPO_KINDS: frozenset[str] = frozenset({"build", "fix"})
OPTIONAL_FIELDS: tuple[str, ...] = ("UNITS",)
#: The verdict scale per kind. The closeout's VERDICT reads the same table.
VERDICTS: dict[str, tuple[str, ...]] = {
    "review": ("PASS", "CONDITIONAL", "FAIL"),
    "verify": ("supported", "refuted", "unverifiable"),
}
#: Fields where an explicit "none" is an answer, not a gap.
NONE_OK: frozenset[str] = frozenset({"CONTEXT-ONLY", "OUT-OF-SCOPE", "INPUTS", "PREREQUISITES", "UNKNOWNS",
                                     "ANGLES-TRIED"})
ALL_FIELDS: tuple[str, ...] = tuple(dict.fromkeys(
    COMMON_FIELDS + OPTIONAL_FIELDS + REPO_FIELDS + tuple(f for fs in KIND_FIELDS.values() for f in fs)))
ALIASES: dict[str, str] = {
    "CLOSEOUT": "CLOSE-OUT", "COMMIT": "COMMITS", "INPUT": "INPUTS", "PREREQS": "PREREQUISITES",
    "PREREQUISITE": "PREREQUISITES", "DELIVERABLES": "DELIVERABLE", "UNIT": "UNITS", "ANGLES": "ANGLES-TRIED",
}
#: Agent types that do no work a parent must account for: read-only search/planning, a page fetch, docs Q&A, the
#: status line, and a fork (it inherits the parent's whole context, so it has no brief to check).
EXEMPT_AGENT_TYPES: tuple[str, ...] = ("Explore", "Plan", "web-fetch", "claude-code-guide", "statusline-setup", "fork")
_EXEMPT_FOLDED = frozenset(t.casefold() for t in EXEMPT_AGENT_TYPES)
#: Anywhere in a prompt: that one spawn is not checked. It lives in the prompt, so it cannot outlast the call.
ESCAPE_MARK = "[no-brief-check]"

#: What each field asks for; the template prints it as the <placeholder>.
HINTS: dict[str, str] = {
    "KIND": "build | fix | review | design | verify | research",
    "SCOPE": "the ONE unit this agent owns; several? list them under UNITS",
    "UNITS": "optional: one unit per line; the closeout answers each",
    "CONTEXT-ONLY": "the parent question and background; context, not work; or none",
    "DELIVERABLE": "what comes back and through which tool",
    "DONE-WHEN": "the one check that counts as done",
    "OUT-OF-SCOPE": "what this agent must not touch; or none",
    "INPUTS": "absolute paths you resolved and checked exist; or none",
    "PREREQUISITES": "credentials BY NAME, account state, egress, manual steps; the agent probes them first and "
                     "stops with STATUS blocked if one fails; or none",
    "REPO": "absolute repo or worktree path",
    "BRANCH": "branch strategy: which branch, never switch, who merges",
    "COMMITS": "commit convention",
    "CLOSE-OUT": "write_memory, log_progress, session_report",
    "SYMPTOM": "expected ...; actual ...",
    "REPRO": "the command or steps that show it",
    "ARTIFACT": "what is under review: path, commit or artifact id",
    "CRITERIA": "what it is judged against",
    "UNKNOWNS": "each external decision as: item SUPPLIED value, or item UNKNOWN blocker or assumption; or none",
    "CLAIM": "the one claim to check",
    "ANGLES-TRIED": "what was already checked, so it is not repeated; or none",
}
_VERDICT_HINTS = {
    "review": "PASS | CONDITIONAL | FAIL; give a provisional verdict at the first finding, update it per angle",
    "verify": "supported | refuted | unverifiable",
}

# `FIELD:` at a line start, tolerating a list bullet, markdown bold and a parenthetical ("DELIVERABLE (build):").
_LABEL_RX = re.compile(
    r"^[ \t]*(?:(?P<lead>[-*>])[ \t]+)?(?P<bold>\*\*|__)?(?P<label>[A-Za-z][A-Za-z /_-]{0,40}?)[ \t]*"
    r"(?:\([^)\n]*\))?[ \t]*(?:\*\*|__)?[ \t]*:(?:\*\*|__)?(?P<rest>.*)$"
)


def _is_list_item(m: re.Match) -> bool:
    """A bulleted ``- name: value`` line is a list item, not a label, unless the label is written as one.

    Templates render labels in capitals and list items in lower case (``- sources: done`` under UNITS), so a
    bulleted label counts only in capitals or bold. Without this, a unit or list item named like a field
    (sources, kind, verified) ended the field it belonged to (todo 427f8699).
    """
    return m.group("lead") in ("-", "*") and not (m.group("bold") or m.group("label").strip().isupper())
_PLACEHOLDER_RX = re.compile(r"<[^<>\n]*>")
NONE_RX = re.compile(r"^(?:none|n/?a|nothing)\b", re.I)
_BULLET_RX = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+")
# Words a finished sentence does not end on. Deliberately short: "a" (option a), "on" (and so on), "in" (log in)
# and "is" (as is) end real sentences.
_CONNECTORS = frozenset("and or but the an to of for with from that which because if when into than must should "
                        "will".split())
_ABS_PATH_RX = re.compile(r"(?<![\w:/.~-])(~?/[^\s`'\"<>|,;()\[\]]+)")
_REL_PATH_RX = re.compile(r"(?<![\w/~.-])(\.{1,2}/[^\s`'\"<>|,;()\[\]]+)")
# Claude Code keeps per-session files under /tmp/claude-<uid>/<project>/<session-id>/ (scratchpad, task output).
_SESSION_DIR_RX = re.compile(
    r"^/tmp/claude-\d+/[^/]+/(?P<sid>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})(?:/|$)")


def _norm_label(raw: str) -> str:
    label = re.sub(r"[\s_]+", "-", raw.strip().upper())
    return ALIASES.get(label, label)


def parse_fields(text: str, known: Iterable[str] = ALL_FIELDS, aliases: dict[str, str] | None = None) -> dict[str, str]:
    """Labelled values of ``text``: {FIELD: value}. A value runs until the next label line.

    ``A/B:`` sets both A and B. An unknown ALL-CAPS label (``TESTS:``) or a ``#`` heading ends the field before it
    without being recorded, so a block with extra sections of its own still parses; an unknown mixed-case label
    (``Note:``) is ordinary text inside the current field. A bulleted line is a label only in capitals or bold
    (``_is_list_item``), and a bulleted unknown label never ends a field: ``- API: done`` is a list item.
    """
    known_set = set(known)
    amap = {**ALIASES, **(aliases or {})}
    collected: dict[str, list[str]] = {}
    current: list[str] = []
    for line in (text or "").splitlines():
        if line.lstrip().startswith("#"):      # a heading or comment starts a new section
            current = []
            continue
        m = _LABEL_RX.match(line)
        if m and _is_list_item(m):
            m = None
        if m:
            parts = [amap.get(p, p) for p in (_norm_label(x) for x in m.group("label").split("/")) if p]
            names = [p for p in parts if p in known_set]
            if names:
                current = names
                for n in names:
                    collected.setdefault(n, []).append(m.group("rest").strip())
                continue
            if (m.group("lead") not in ("-", "*") and m.group("label").strip().isupper()
                    and len(m.group("label").strip()) >= 3):
                current = []
                continue
        for n in current:
            collected[n].append(line)
    return {k: "\n".join(v).strip() for k, v in collected.items()}


def is_blank(value: str | None, name: str, none_ok: frozenset[str] = NONE_OK) -> bool:
    """True when ``value`` answers nothing: absent, empty, an unfilled <placeholder>, or "none" where none is no answer."""
    v = (value or "").strip().strip("`*_ ").strip()
    if not v or v in {"?", "...", "…", "-", "—", "tbd", "TBD", "todo", "TODO"}:
        return True
    if _PLACEHOLDER_RX.fullmatch(v):
        return True
    if NONE_RX.match(v) and name not in none_ok:
        return True
    return False


def items(value: str, *, commas: bool = False) -> list[str]:
    """A field value as its list items: one per line (bullets stripped); a single line splits on ';' (and ',')."""
    lines = [_BULLET_RX.sub("", ln).strip() for ln in (value or "").splitlines()]
    lines = [ln for ln in lines if ln]
    if len(lines) == 1:
        sep = r"[;,]" if commas else r";"
        lines = [p.strip() for p in re.split(sep, lines[0]) if p.strip()]
    return lines


def truncation_signs(text: str) -> list[str]:
    """Signs the text was cut off: an unclosed code block or bracket, or a last line that stops mid-sentence."""
    signs: list[str] = []
    lines = (text or "").splitlines()
    if sum(1 for ln in lines if ln.lstrip().startswith("```")) % 2:
        signs.append("unclosed code block (odd number of ``` fences)")
    for opening, closing in ("()", "[]", "{}"):
        if text.count(opening) > text.count(closing):
            signs.append(f"unclosed '{opening}' ({text.count(opening)} opened, {text.count(closing)} closed)")
    tail = next((ln.strip() for ln in reversed(lines) if ln.strip()), "")
    tail = tail.rstrip("*_` ").rstrip()
    if tail.endswith(("...", "…")):
        signs.append(f"ends in an ellipsis ({tail[-40:]!r})")
    elif tail and tail[-1] in ",;:(-–—&+=":
        signs.append(f"ends mid-sentence ({tail[-40:]!r})")
    elif tail and tail[-1].isalnum():
        last_word = re.sub(r"[^\w]", "", tail.split()[-1]).lower()
        if last_word in _CONNECTORS:
            signs.append(f"ends mid-sentence ({tail[-40:]!r})")
    return signs


@dataclass
class BriefCheck:
    """What a brief is missing. ``ok`` only when there is nothing to fix."""

    kind: str | None
    fields: dict[str, str]
    required: list[str]
    missing: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    truncation: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not (self.missing or self.problems or self.truncation)


def kind_of(value: str | None) -> str | None:
    words = re.findall(r"[a-z]+", (value or "").lower())
    return words[0] if words else None


def targets_repo(fields: dict[str, str], kind: str | None) -> bool:
    """A brief targets a repo when its kind changes files, or it names a repo, branch or commit convention."""
    return kind in REPO_KINDS or any(not is_blank(fields.get(f), f) for f in ("REPO", "BRANCH", "COMMITS"))


def required_fields(kind: str | None, repo: bool) -> list[str]:
    """Every field a brief of ``kind`` must carry, in template order."""
    out = list(COMMON_FIELDS)
    out += list(KIND_FIELDS.get(kind or "", ()))
    if repo:
        out += list(REPO_FIELDS)
    return out


def _rooted_here(path: str) -> bool:
    """True when ``path`` is a claim about THIS filesystem: its first component exists at ``/``.

    A leading slash is a shape, not a resource. ``/api/design-engine/usage`` (an HTTP route) and
    ``/home/<user>/gone.py`` (a missing file) share it, so reading every slash-token as a file refused routes as
    "does not exist" (todo 21fb5be7) — and the documented workaround, ``GET /api/...``, was refused the same way. A
    route's first segment is not a directory of this machine; a missing file's is (``/home``, ``/tmp``, ``/mnt``).
    """
    first = path.lstrip("/").split("/", 1)[0]
    return bool(first) and os.path.lexists("/" + first)


def _check_paths(name: str, value: str, session_id: str | None, problems: list[str]) -> list[str]:
    """Filesystem path tokens of ``value``; each must resolve, and none may sit in another session's tmp tree.

    An absolute token not rooted in this filesystem (a URL route) is not a path and is neither checked nor returned.
    """
    found = []
    for rel in _REL_PATH_RX.findall(value):
        problems.append(f"{name}: {rel} is relative; give the absolute path")
    for raw in _ABS_PATH_RX.findall(value):
        token = raw.rstrip(".:")
        if not token or token == "/":
            continue
        path = os.path.expanduser(token)
        if not _rooted_here(path):
            continue
        found.append(token)
        if any(c in token for c in "*?{}$"):
            continue
        m = _SESSION_DIR_RX.match(path)
        if m and session_id and m.group("sid") != session_id:
            problems.append(f"{name}: {token} is inside another session's tmp dir; copy what the agent needs to a "
                            "durable path first")
        elif not os.path.exists(path):
            problems.append(f"{name}: {token} does not exist; resolve and check every input before the spawn")
    return found


#: An okuro row id as briefs cite it: an 8-hex handle or a full uuid.
_ROW_ID_RX = re.compile(r"(?<![0-9a-f-])[0-9a-f]{8}(?:-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})?(?![0-9a-f-])")
#: Fields that say what the agent WORKS on (OUT-OF-SCOPE and CONTEXT-ONLY name what it must not touch).
_WORK_FIELDS = ("SCOPE", "UNITS", "INPUTS", "DELIVERABLE", "SYMPTOM", "REPRO")


def _real_load_problems(fields: dict[str, str], missing: list[str]) -> list[str]:
    """Disaster guard P1: a brief that changes a scheduler/runtime/GPU-lease path makes a real-load run its done."""
    from okuro.system.real_load import named_in

    paths = named_in("\n".join(fields.get(f, "") for f in _WORK_FIELDS))
    if not paths or "DONE-WHEN" in missing or re.search(r"real[- _]load", fields.get("DONE-WHEN", ""), re.I):
        return []
    return [f"DONE-WHEN: this brief changes a scheduler/runtime/GPU-lease path ({', '.join(paths[:3])}); done is a "
            "real-load run under a lease after the deploy (python -m okuro.system.real_load accept), never tests or "
            "replays alone — say so, and do not forbid the lease it needs"]


def _provenance_rows(ids: set[str]) -> list[dict]:
    """artifacts and memories a brief cites, with whose word they carry. A prefix matching two rows is skipped."""
    from okuro.db import get_db

    db = get_db()
    out: list[dict] = []
    for rid in sorted(ids)[:30]:
        lo, hi = rid[:36], rid[:36] + "~"
        for store, sql in (
            ("artifact", "SELECT id, kind, title, authority, quote_status FROM artifacts WHERE id >= ? AND id < ? "
                         "LIMIT 2"),
            ("memory", "SELECT id, topic AS kind, '' AS title, authority, quote_status FROM agent_memory "
                       "WHERE id >= ? AND id < ? LIMIT 2"),
        ):
            rows = db.fetchall(sql, (lo, hi))
            if len(rows) == 1:
                out.append({"store": store, **dict(rows[0])})
    return out


def _owner_ok_problems(text: str, lookup) -> list[str]:
    """Disaster guard P2: a build on a plan the owner did not endorse needs his recorded OK, named in the brief.

    17 Nov: a design was posted and its builder spawned 76 s later with no owner message in between. A plan
    artifact carries its provenance (okuro.sense.provenance); building on an agent_proposal (or an unverified
    legacy plan) needs a row the owner endorsed — authority owner_decision, his quote not proven absent
    (okuro.sense.quote_check) — cited in the same brief. An unreadable store never blocks a spawn.
    """
    ids = set(_ROW_ID_RX.findall(text or ""))
    if not ids:
        return []
    try:
        rows = (lookup or _provenance_rows)(ids)
    except Exception:  # noqa: BLE001 — a store problem is not a brief problem
        return []
    endorsed = [r for r in rows if r.get("authority") == "owner_decision" and r.get("quote_status") != "not_found"]
    plans = [r for r in rows if r.get("store") == "artifact" and r.get("kind") == "plan" and r not in endorsed]
    if not plans or endorsed:
        return []
    return [f"SCOPE: builds on plan {p['id'][:8]} ({(p.get('title') or '')[:50]!r}), which the owner has not "
            "endorsed. Record his OK first — write_memory(topic='decision', authority='owner_decision', "
            "owner_quote=<his words, verbatim, where/when>) — and name that memory in the brief" for p in plans[:3]]


def check_brief(text: str, *, session_id: str | None = None, lookup=None, owner_ok: bool = True) -> BriefCheck:
    """Check one brief. Never raises on odd input; an empty text is simply missing everything.

    ``owner_ok=False`` skips the P2 plan check — only for a brief okuro renders from a plan the owner already
    approved through the orchestrator's plan gate. ``lookup`` replaces the store read (tests).
    """
    text = text or ""
    fields = parse_fields(text)
    problems: list[str] = []
    kind = None
    if not is_blank(fields.get("KIND"), "KIND"):
        if "|" in fields["KIND"]:
            problems.append("KIND: pick one kind, not the list")
        else:
            kind = kind_of(fields["KIND"])
            if kind not in KINDS:
                problems.append(f"KIND: {kind!r} is not one of {' | '.join(KINDS)}")
                kind = None
    repo = targets_repo(fields, kind)
    required = required_fields(kind, repo)
    missing = [f for f in required if is_blank(fields.get(f), f)]

    if "INPUTS" not in missing and not NONE_RX.match(fields.get("INPUTS", "").strip("`*_ ")):
        _check_paths("INPUTS", fields["INPUTS"], session_id, problems)
    if repo and "REPO" not in missing and not _check_paths("REPO", fields["REPO"], session_id, problems):
        problems.append("REPO: give the absolute path of the repo or worktree")
    if repo and "CLOSE-OUT" not in missing:
        from okuro.sense.closeout import REQUIRED_TOOLS

        close = fields["CLOSE-OUT"]
        if "session_closeout" not in close and not all(t in close for t in REQUIRED_TOOLS):
            problems.append(f"CLOSE-OUT: name the close-out tools ({', '.join(REQUIRED_TOOLS)})")
    if kind == "fix" and "SYMPTOM" not in missing:
        low = fields["SYMPTOM"].lower()
        if "expected" not in low or "actual" not in low:
            problems.append("SYMPTOM: state expected vs actual")
    if kind in VERDICTS and "VERDICT" not in missing:
        low = fields["VERDICT"].lower()
        absent = [v for v in VERDICTS[kind] if v.lower() not in low]
        if absent:
            problems.append(f"VERDICT: name the scale {' | '.join(VERDICTS[kind])}")
    if kind in REPO_KINDS:
        problems += _real_load_problems(fields, missing)
        if owner_ok:
            problems += _owner_ok_problems(text, lookup)
    if kind == "design" and "UNKNOWNS" not in missing and not NONE_RX.match(fields["UNKNOWNS"].strip("`*_ ")):
        for it in items(fields["UNKNOWNS"]):
            if not re.search(r"\b(?:SUPPLIED|UNKNOWN)\b", it, re.I):
                problems.append(f"UNKNOWNS: {it[:60]!r} is not marked SUPPLIED or UNKNOWN")
    return BriefCheck(kind=kind, fields=fields, required=required, missing=missing, problems=problems,
                      truncation=truncation_signs(text))


def brief_repo(text: str | None) -> str | None:
    """The absolute path a brief's ``REPO`` field names, or None (no field, ``none``, a relative path). Bootstrap
    reads it to tell a subagent in a worktree which cortex scope answers for it (todo 95e230e6)."""
    value = parse_fields(text or "").get("REPO", "")
    token = (value.split() or [""])[0].strip("`*_'\"")
    return token if token.startswith("/") or re.match(r"^[A-Za-z]:[\\/]", token) else None


def brief_units(text: str) -> list[str]:
    """The unit names a brief's UNITS field assigns ([] when it has none): the closeout answers each one."""
    value = parse_fields(text or "").get("UNITS", "")
    if is_blank(value, "UNITS"):
        return []
    out = []
    for it in items(value, commas=True):
        key = re.split(r"\s+[—–-]\s+|:|\(", it, maxsplit=1)[0].strip().strip("`*_#")
        if key:
            out.append(key)
    return out


def render_fields(pairs: Iterable[tuple[str, str]]) -> str:
    """``FIELD: value`` lines in the given order; the dispatcher renders its briefs through this."""
    return "\n".join(f"{name}: {value}" for name, value in pairs)


def render_template(kind: str | None = None, *, repo: bool | None = None) -> str:
    """The fill-in brief for ``kind``. Unknown kind: the common fields plus every kind's extras, each labelled."""
    if kind in KINDS:
        use_repo = targets_repo({}, kind) if repo is None else repo
        names = required_fields(kind, use_repo)
        lines = [f"{n}: {kind}" if n == "KIND" else f"{n}: <{_hint(n, kind)}>" for n in names]
        lines.insert(2, f"UNITS: <{HINTS['UNITS']}>")
        return "\n".join(lines)
    lines = [f"{n}: <{HINTS[n]}>" for n in COMMON_FIELDS]
    lines.insert(2, f"UNITS: <{HINTS['UNITS']}>")
    lines.append("# in a repo (build, fix, or any brief that commits) add:")
    lines += [f"{n}: <{HINTS[n]}>" for n in REPO_FIELDS]
    for k, extra in KIND_FIELDS.items():
        lines.append(f"# KIND {k} adds:")
        lines += [f"{n}: <{_hint(n, k)}>" for n in extra]
    return "\n".join(lines)


def _hint(name: str, kind: str | None) -> str:
    if name == "VERDICT":
        return _VERDICT_HINTS.get(kind or "", " | ".join(v for vs in VERDICTS.values() for v in vs))
    return HINTS[name]


def is_exempt(agent_type: str | None) -> bool:
    """True for agent types the contract does not cover (see EXEMPT_AGENT_TYPES)."""
    return (agent_type or "").strip().casefold() in _EXEMPT_FOLDED


def gate_spawn(prompt: str, agent_type: str = "", *, session_id: str | None = None) -> tuple[bool, str]:
    """Decide one spawn: (True, "") lets it run; (False, message) refuses it with what to fix and the template.

    An empty ``agent_type`` is the general-purpose default and IS checked.
    """
    if is_exempt(agent_type) or ESCAPE_MARK in (prompt or ""):
        return True, ""
    check = check_brief(prompt or "", session_id=session_id)
    if check.ok:
        return True, ""
    out = [f"BRIEF REFUSED: this prompt is not a complete okuro brief "
           f"(subagent_type {agent_type or 'general-purpose'}, KIND {check.kind or 'unknown'})."]
    if check.missing:
        out.append("Missing: " + ", ".join(check.missing))
    if check.problems:
        out.append("Problems:")
        out += [f"  - {p}" for p in check.problems]
    if check.truncation:
        out.append("Looks cut off: " + "; ".join(check.truncation))
    out.append("")
    out.append("Add the labelled fields and spawn again. Template (one `FIELD:` per line, fill every <...>):")
    out.append("")
    out.append(render_template(check.kind))
    out.append("")
    exempt = ", ".join(EXEMPT_AGENT_TYPES)
    out.append(f"Not checked: subagent types {exempt}. One spawn only: put {ESCAPE_MARK} in its prompt.")
    return False, "\n".join(out)
