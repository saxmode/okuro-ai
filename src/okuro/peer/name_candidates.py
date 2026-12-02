# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: New person names okuro saw in its own memory — the STORE (owner
#   decisions 87d531b2, f40bc130, 5064ac04; plan 42004a51 §5-§9, critique
#   23f1947c). A name, when and how often it was seen, memory ids; never a
#   quote or text. The name rules (normalise, fingerprint, known / owner /
#   stoplist / blocked), the project ALLOWLIST, the 30-day forget, the owner's
#   Add / Not a person / Never ask, and the person_add / person_erase hooks.
# index: constants | the fingerprint key (keyring, by NAME) | normalise / tokens |
#   fingerprint | Index (known people, the owner, the stoplist) | screen (the
#   post-filter) | rules (allowlist, blocks) | state | record | purge |
#   shown (recount at read) | owner reads + actions | hooks
# AGENT_HEADER_END -->
"""The candidate store of the new-names finder.

WHAT IS KEPT (owner decision 87d531b2): the name as a memory wrote it, the ids
of the memories that named it (with their session key and date), first and
last seen, and when it qualified. Nothing else: no quote, no snippet, no
project, no topic. A candidate is forgotten ``TTL_DAYS`` after it was first
kept; a later sighting never moves that date.

WHAT IS SHOWN. A candidate is shown only at ``>= 2`` memories in ``>= 2``
sessions, RECOUNTED AT READ (critique m2): a memory that was superseded or
pruned no longer counts, a supersede replaces the ref it corrects, and a
memory whose project the owner no longer lets okuro read counts only as
``held``.

THE PROJECT ALLOWLIST (owner decision 5064ac04, critique B2): okuro reads a
memory for names only when its project is one the owner TICKED. Default deny:
a new project is never read until he ticks it, a memory with no project never.
Before the owner ticked the list once, the scan reads nothing.

THE NAME RULES (plan §5, critique m1). A name is dropped when it is not a
plain name shape, is cited as an author, is on the stoplist (projects,
companies, model providers, okuro's own words), is the owner, is a KNOWN
person — every ``persons`` row, inactive, merged and dry-run ones included —
or is blocked. Known: titles and initials are stripped first; one token alone
is known when it equals any token of a known name (a first name or a
surname); two or more tokens are known when first and last token match a
known name's. A full name whose first token is a one-word person stays, with
the hint "Could be <name>". (The person page's memory-link ``_name_rule``
answers the reverse question — is this person named in a text — and has no
title, initial or surname handling; the people source is the same,
``agent_people``. That owner-only module is never imported from here.)

THE FINGERPRINT. ``name_key`` and every block are HMAC-SHA256 of the
normalised name under the keyring secret ``okuro-people-name-key`` (created
on first use; read by NAME, the value never leaves this module's locals).
"Not a person" and "Never ask" keep only that fingerprint: a pseudonym, not
an erasure — the scan derives it again each night, which is how a blocked
name stays out (critique m9).

NOTHING HERE LOGS, RAISES OR RETURNS A NAME outside the owner's reads: errors
name a class or a code, logs carry counts (critique m5).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import secrets
import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Optional

log = logging.getLogger("okuro.peer.name_candidates")

#: The keyring secret the fingerprints are keyed with — a NAME, never a value.
KEY_NAME = "okuro-people-name-key"
TTL_DAYS = 30
EVIDENCE_MAX = 20
MIN_MEMORIES = 2
MIN_SESSIONS = 2
PROJECT = "okuro-people"
#: The web dialog (pages/people-ng.tsx `?capture=new-names`).
DIALOG_PATH = "/deliver/people?capture=new-names"
#: The weekly digest's todo key: people:name-digest:<YYYY>-W<ww>. The upper-case
#: W can never equal a person slug (slugs are lower case), so person_erase's
#: ``people:<kind>:<person_id>`` match never takes it.
DIGEST_EVENT_PREFIX = "people:name-digest:"
#: The one-time "tick the projects" todo; ONCE is upper case for the same reason.
SETUP_EVENT_ID = "people:name-setup:ONCE"
#: The one nameless todo when person_erase could not write a name block (the
#: keyring unreadable); SKIPPED is upper case for the same reason.
BLOCK_SKIPPED_EVENT_ID = "people:name-block:SKIPPED"
#: Pre-ticked on the owner's one-time list: his private context and the people
#: project. Plus every project a person is engaged in (an owner-declared link,
#: metadata only — no memory is read to suggest a project). NEVER pre-ticked: a
#: project named after a company in the CRM (``<company>`` or ``<company>-…``)
#: — the confidential deal / valuation work is of that kind (owner decision
#: 5064ac04 names those projects; a rule over the CRM keeps every company's
#: name out of the code) — and a third-party clone (``__``).
SUGGESTED_PROJECTS: tuple[str, ...] = ("personal", "okuro-people")

BLOCK_NAME, BLOCK_TOKEN, READ_PROJECT = "block_name", "block_token", "read_project"
DISMISS_REASONS = frozenset({"not_person", "never_ask"})
#: The owner's Add: "work" or private; private as friend or family (peer.scope
#: PRIVATE_TYPES), so a family name never becomes a professional contact with a
#: survey todo (critique m8).
ADD_RELATIONS: dict[str, str] = {"work": "professional", "friend": "friend", "family": "family"}

_DB_FMT = "%Y-%m-%d %H:%M:%S"


class NameKeyUnavailable(RuntimeError):
    """The fingerprint key could not be read or created. Carries no value."""


def _db(db=None):
    if db is not None:
        return db
    from okuro.db import get_db

    return get_db()


def _utc(now: Optional[datetime] = None) -> datetime:
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc)


def stamp(now: Optional[datetime] = None) -> str:
    return _utc(now).strftime(_DB_FMT)


def _iso(ts: Optional[str]) -> Optional[str]:
    from okuro.peer.stamps import iso_z

    return iso_z(ts)


# ── the fingerprint key (keyring, by NAME) ───────────────────────────────


def _key_store():
    """The vault okuro's server-side code reads secrets from."""
    from okuro.keyring.mcp_tools import _get_storage

    return _get_storage()


def fingerprint_key(*, create: bool = True) -> bytes:
    """The HMAC key, created on first use. :class:`NameKeyUnavailable` when
    the vault cannot be read (the caller stops: without the key no block can
    be checked)."""
    try:
        store = _key_store()
        value = store.get_key(KEY_NAME)
        if value is None and create:
            store.add_key(KEY_NAME, secrets.token_hex(32))
            value = store.get_key(KEY_NAME)
    except Exception as exc:  # noqa: BLE001 — the class only, never a value
        raise NameKeyUnavailable(f"keyring unreadable ({type(exc).__name__})") from None
    if not value:
        raise NameKeyUnavailable("no fingerprint key")
    return str(value).encode("utf-8")


def key_or_none() -> Optional[bytes]:
    try:
        return fingerprint_key()
    except NameKeyUnavailable:
        log.warning("name fingerprint key unavailable")
        return None


# ── normalise / tokens / fingerprint ─────────────────────────────────────

#: Stripped before a name is compared: titles and honorifics (lower case, no dot).
_TITLES = frozenset({"dr", "prof", "mr", "mrs", "ms", "mx", "miss", "sir", "dame", "herr", "frau",
                     "lic", "dipl", "ing", "mag", "phd", "md", "mba", "msc", "bsc", "jr", "sr"})
#: Lower-case name particles allowed inside a name ("Ludwig van Rhee").
_PARTICLES = frozenset({"van", "von", "de", "der", "den", "da", "di", "du", "la", "le", "del",
                        "della", "dos", "das", "ten", "ter", "zu", "af", "al", "bin", "ibn"})


def normalise(name: str) -> str:
    """Casefolded, accents folded, titles and initials stripped, one space."""
    s = unicodedata.normalize("NFKD", str(name or ""))
    s = "".join(c for c in s if not unicodedata.combining(c)).casefold().replace("’", "'")
    out = []
    for w in re.split(r"[\s\-_/]+", s):
        w = w.strip(".,;:()[]{}\"'").rstrip(".")
        if not w or w in _TITLES or len(w) == 1:
            continue
        out.append(w)
    return " ".join(out)


def tokens(name: str) -> list[str]:
    return normalise(name).split()


def fingerprint(norm: str, key: bytes) -> str:
    """HMAC-SHA256 hex of an already normalised name or token."""
    return hmac.new(key, norm.encode("utf-8"), hashlib.sha256).hexdigest()


# ── the index: known people, the owner, the stoplist ─────────────────────

#: okuro's own words, model providers and tools a memory names with a capital
#: — never a person. Single tokens, normalised.
VOCAB: frozenset[str] = frozenset({
    "okuro", "claude", "codex", "gemini", "opus", "sonnet", "haiku", "fable", "anthropic",
    "openai", "gpt", "qwen", "llama", "ollama", "mistral", "deepseek", "gemma", "phi",
    "comfyui", "python", "docker", "caddy", "github", "gitlab", "linux", "ubuntu", "chrome",
    "chromium", "playwright", "react", "vite", "vitest", "tailwind", "sqlite", "postgres",
    "supabase", "fastapi", "pydantic", "alpine", "n8n", "figma", "slack", "gmail", "notion",
    "miro", "prism", "cortex", "bitwig", "resolve", "davinci", "nvidia", "cuda", "systemd",
    "uvicorn", "pytest", "node", "npm", "rust", "bash", "make", "studio", "slotline", "keyring",
    "bridge", "gateway", "daemon", "orchestrator",
})


@dataclass
class Index:
    """What a name is compared with — built once per run, never stored."""

    tokens: set[str] = field(default_factory=set)            # every token of a known name
    pairs: set[tuple[str, str]] = field(default_factory=set)  # (first, last), both orders
    full: set[str] = field(default_factory=set)               # every known name, normalised
    one_word: dict[str, list[str]] = field(default_factory=dict)  # token → one-word persons
    stop_full: set[str] = field(default_factory=set)
    stop_tokens: set[str] = field(default_factory=set)

    def add_known(self, name: str, *, hint: bool) -> None:
        toks = tokens(name)
        if not toks:
            return
        self.tokens.update(toks)
        self.full.add(" ".join(toks))
        if len(toks) == 1:
            if hint:
                self.one_word.setdefault(toks[0], []).append(name)
            return
        self.pairs.add((toks[0], toks[-1]))
        self.pairs.add((toks[-1], toks[0]))

    def add_stop(self, name: str) -> None:
        toks = [t for t in re.split(r"[\s\-_./]+", str(name or "").casefold()) if t]
        norm = normalise(" ".join(toks))
        if not norm:
            return
        self.stop_full.add(norm)
        if len(norm.split()) == 1:
            self.stop_tokens.add(norm)


def build_index(db=None) -> Index:
    """Known people (every persons row, inactive and dry-run ones included),
    the owner, and the stoplist (projects, companies, providers, VOCAB)."""
    db = _db(db)
    idx = Index(stop_tokens=set(VOCAB), stop_full=set(VOCAB))
    for r in db.fetchall("SELECT display_name FROM persons"):
        idx.add_known(r["display_name"] or "", hint=True)
    try:
        from okuro.yu.profile import owner_display_name

        owner = owner_display_name(fallback="")
    except Exception:  # noqa: BLE001 — no profile: nothing to add
        owner = ""
    if owner:
        idx.add_known(owner, hint=False)
    for r in db.fetchall("SELECT id, name FROM projects"):
        idx.add_stop(r["id"])
        idx.add_stop(r["name"])
    try:
        for r in db.fetchall("SELECT id, name FROM companies"):
            idx.add_stop(r["id"])
            idx.add_stop(r["name"])
    except Exception:  # noqa: BLE001 — a store without the CRM tables
        pass
    try:
        from okuro.bridge.config import load_config

        for pid in (load_config().get("providers") or {}):
            idx.add_stop(pid)
    except Exception:  # noqa: BLE001 — no bridge config: VOCAB holds the usual ones
        pass
    return idx


def is_known(norm: str, idx: Index) -> bool:
    toks = norm.split()
    if not toks:
        return True
    if len(toks) == 1:
        return toks[0] in idx.tokens
    return norm in idx.full or (toks[0], toks[-1]) in idx.pairs


def could_be(name: str, idx: Index) -> list[str]:
    """One-word persons a full name may be ("Could be <name>")."""
    toks = tokens(name)
    if len(toks) < 2:
        return []
    return sorted(set(idx.one_word.get(toks[0], [])))


# ── screen: the deterministic post-filter (plan §5) ──────────────────────

_TOKEN_OK = re.compile(r"^[^\W\d_][^\W\d_'’.\-]*(?:['’\-][^\W\d_]+)*\.?$")
#: What follows an author cited as a reference: "Name 1999", "Name (1999)",
#: "Name, 1999", "Name et al", "Name & Other", "Name and Other (1999)". A
#: date ("Name 2026-11-23", "met Name in 2026") is not a citation.
_YEAR = r"\(?\s*(?:1[5-9]|20)\d{2}[a-z]?(?![\d\-/.:])"
_CITATION = re.compile(
    rf"^(?:\s*,)?\s*{_YEAR}"
    r"|^\s*(?:et\s+al\b|&)"
    rf"|^\s*(?:and|und)\s+[^\W\d_][\w'’\-]*\s*,?\s*{_YEAR}")
_INNER_CAP_OK = re.compile(r"^(?:Mc|Mac|O['’]|D['’]|De|Di|Da|La|Le)[A-Z]")


def shape_ok(name: str) -> bool:
    """1–4 capitalised tokens (lower-case particles inside), 2–40 characters."""
    if not (2 <= len(name) <= 40) or name != name.strip():
        return False
    parts = name.split(" ")
    words = [p for p in parts if p.lower() not in _PARTICLES]
    if not 1 <= len(words) <= 4 or "" in parts:
        return False
    for i, p in enumerate(parts):
        if p.lower() in _PARTICLES and 0 < i < len(parts) - 1:
            continue
        if not _TOKEN_OK.match(p) or not p[0].isupper():
            return False
        letters = [c for c in p if c.isalpha()]
        if len(letters) >= 2 and all(c.isupper() for c in letters):
            return False                          # an acronym: GPU, API
        inner = [c for j, c in enumerate(p) if j > 0 and c.isupper() and p[j - 1] not in "-'’"]
        if inner and not _INNER_CAP_OK.match(p):
            return False                          # camelCase: a product, not a name
    return True


def cited(name: str, text: str) -> bool:
    """True when an occurrence is followed by a year, "et al" or "&" (an author)."""
    start = 0
    while (at := text.find(name, start)) >= 0:
        if _CITATION.match(text[at + len(name):]):
            return True
        start = at + 1
    return False


@dataclass(frozen=True)
class Blocks:
    names: frozenset[str] = frozenset()
    tokens: frozenset[str] = frozenset()


def blocks(db=None) -> Blocks:
    db = _db(db)
    rows = db.fetchall("SELECT kind, key FROM person_name_scan_rules WHERE kind IN (?, ?)",
                       (BLOCK_NAME, BLOCK_TOKEN))
    return Blocks(frozenset(r["key"] for r in rows if r["kind"] == BLOCK_NAME),
                  frozenset(r["key"] for r in rows if r["kind"] == BLOCK_TOKEN))


def is_blocked(norm: str, key: bytes, b: Blocks) -> bool:
    if fingerprint(norm, key) in b.names:
        return True
    toks = norm.split()
    return len(toks) == 1 and fingerprint(toks[0], key) in b.tokens


#: Why a name the model returned is not kept (counted, never logged with it).
DROP_REASONS = ("not_in_text", "shape", "cited", "stoplist", "known", "blocked")


def _not_new(norm: str, idx: Index, key: Optional[bytes], b: Blocks) -> Optional[str]:
    """The checks that can change after a name was kept (a person added, a
    block written): run at the scan AND again at every read."""
    if not norm or norm in idx.stop_full or any(t in idx.stop_tokens for t in norm.split()):
        return "stoplist"
    if is_known(norm, idx):
        return "known"
    if key is not None and is_blocked(norm, key, b):
        return "blocked"
    return None


def screen(name: Any, text: str, idx: Index, key: bytes, b: Blocks) -> Optional[str]:
    """None when ``name`` may be kept, else the DROP_REASONS code."""
    if not isinstance(name, str) or not name or name not in text:
        return "not_in_text"
    if not shape_ok(name):
        return "shape"
    if cited(name, text):
        return "cited"
    return _not_new(normalise(name), idx, key, b)


# ── rules: the project allowlist ─────────────────────────────────────────


def read_projects(db=None) -> set[str]:
    db = _db(db)
    return {r["key"] for r in db.fetchall(
        "SELECT key FROM person_name_scan_rules WHERE kind = ?", (READ_PROJECT,))}


def _company_keys(db) -> set[str]:
    keys: set[str] = set()
    try:
        for r in db.fetchall("SELECT id, name FROM companies"):
            for v in (r["id"], r["name"]):
                k = re.sub(r"[^a-z0-9]+", "-", str(v or "").casefold()).strip("-")
                if k:
                    keys.add(k)
    except Exception:  # noqa: BLE001 — a store without the CRM tables
        pass
    return keys


def suggested_projects(db=None) -> set[str]:
    """Pre-ticked on the one-time list: SUGGESTED_PROJECTS + every project a
    person is engaged in — never a project named after a CRM company, never
    a clone (``__``). A suggestion only: nothing is read before the owner
    saves his ticks."""
    db = _db(db)
    out = set(SUGGESTED_PROJECTS)
    try:
        out |= {r["project_slug"] for r in db.fetchall(
            "SELECT DISTINCT project_slug FROM engagements WHERE project_slug IS NOT NULL")}
    except Exception:  # noqa: BLE001 — a store without the CRM tables
        pass
    companies = _company_keys(db)
    return {p for p in out if p and "__" not in p
            and not any(p == c or p.startswith(c + "-") for c in companies)}


# ── state ────────────────────────────────────────────────────────────────


def load_state(db=None) -> dict[str, Any]:
    db = _db(db)
    row = db.fetchone("SELECT * FROM person_name_scan_state WHERE id = 1")
    if not row:          # a store migrated before 277 never lacks it; a test might
        db.execute("INSERT OR IGNORE INTO person_name_scan_state (id, watermark_at) "
                   "VALUES (1, datetime('now'))")
        row = db.fetchone("SELECT * FROM person_name_scan_state WHERE id = 1")
    out = dict(row)
    out["watermark_ids"] = _loads(out.get("watermark_ids"), [])
    out["last_counts"] = _loads(out.get("last_counts"), {})
    return out


def save_state(db, **fields: Any) -> None:
    cols = []
    vals: list[Any] = []
    for k, v in fields.items():
        if k not in ("watermark_at", "watermark_ids", "stuck_id", "stuck_runs",
                     "projects_confirmed_at", "last_run_at", "last_outcome", "last_counts"):
            raise KeyError(k)
        cols.append(f"{k} = ?")
        vals.append(json.dumps(v) if isinstance(v, (list, dict)) else v)
    db.execute(f"UPDATE person_name_scan_state SET {', '.join(cols)} WHERE id = 1", tuple(vals))


def _loads(raw: Any, empty: Any) -> Any:
    try:
        v = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return empty
    return v if isinstance(v, type(empty)) else empty


# ── record a sighting ────────────────────────────────────────────────────


def session_key(session_id: Optional[str], source_agent: Optional[str], created_at: str) -> str:
    """The session a memory came from; a row without one counts as
    ``anon:<source_agent>:<date>``."""
    return session_id or f"anon:{source_agent or 'unknown'}:{str(created_at)[:10]}"


def _qualifies(evidence: list[dict]) -> bool:
    return (len({e["m"] for e in evidence}) >= MIN_MEMORIES
            and len({e["s"] for e in evidence}) >= MIN_SESSIONS)


def record(db, name: str, *, key: bytes, memory_id: str, session: str, at: str,
           supersedes: Optional[str] = None, now: Optional[datetime] = None) -> bool:
    """Keep one sighting of ``name`` in memory ``memory_id``. A supersede
    REPLACES the ref it corrects (critique m2). Returns True for a new row.
    ``expires_at`` is set once, at insert."""
    nk = fingerprint(normalise(name), key)
    entry = {"m": memory_id, "s": session, "at": at}
    with db.write() as conn:
        row = conn.execute("SELECT id, evidence, first_seen, last_seen, qualified_at "
                           "FROM person_name_candidates WHERE name_key = ?", (nk,)).fetchone()
        if row is None:
            created = stamp(now)
            conn.execute(
                "INSERT INTO person_name_candidates (id, name_key, display_name, evidence, "
                "first_seen, last_seen, expires_at, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                ("nc_" + uuid.uuid4().hex[:12], nk, name, json.dumps([entry]), at, at,
                 (_utc(now) + timedelta(days=TTL_DAYS)).strftime(_DB_FMT), created))
            return True
        ev = [e for e in _loads(row["evidence"], []) if isinstance(e, dict)
              and e.get("m") not in (memory_id, supersedes)]
        ev.append(entry)
        ev = sorted(ev, key=lambda e: str(e.get("at") or ""))[-EVIDENCE_MAX:]
        qualified = row["qualified_at"] or (stamp(now) if _qualifies(ev) else None)
        conn.execute(
            "UPDATE person_name_candidates SET evidence = ?, first_seen = ?, last_seen = ?, "
            "qualified_at = ? WHERE id = ?",
            (json.dumps(ev), min(row["first_seen"], at), max(row["last_seen"], at),
             qualified, row["id"]))
    return False


def purge_expired(db=None, now: Optional[datetime] = None) -> int:
    """Forget every candidate past its 30 days. Runs on EVERY scan and
    digest run, scan or not (critique m7); reads filter on it too."""
    db = _db(db)
    cur = db.execute("DELETE FROM person_name_candidates WHERE expires_at <= ?", (stamp(now),))
    return cur.rowcount or 0


# ── shown: the recount at read ───────────────────────────────────────────


@dataclass
class Shown:
    id: str
    name: str
    memories: list[dict]       # active, readable: {m, s, at, project}
    held: int                  # active, but its project is no longer read
    first_seen: str
    last_seen: str
    expires_at: str
    qualified_at: Optional[str]
    digested_at: Optional[str]

    @property
    def sessions(self) -> int:
        return len({e["s"] for e in self.memories})


def _memory_facts(db, ids: Iterable[str]) -> dict[str, dict]:
    """id → {project, created_at} of the ACTIVE memories among ``ids``."""
    ids = sorted({i for i in ids if i})
    out: dict[str, dict] = {}
    for start in range(0, len(ids), 400):
        chunk = ids[start:start + 400]
        marks = ", ".join("?" for _ in chunk)
        for r in db.fetchall(
                f"SELECT id, project, created_at FROM agent_memory WHERE id IN ({marks}) "
                "AND confidence > 0.1 AND id NOT IN "
                "(SELECT supersedes FROM agent_memory WHERE supersedes IS NOT NULL)",
                tuple(chunk)):
            out[r["id"]] = {"project": r["project"], "created_at": r["created_at"]}
    return out


def shown(db=None, now: Optional[datetime] = None, *, key: Optional[bytes] = None,
          idx: Optional[Index] = None) -> list[Shown]:
    """The candidates the owner may be asked about: not expired, still not
    known / owner / blocked (a person added since by an agent drops out, and
    its row goes), ``>= 2`` active readable memories in ``>= 2`` sessions.
    Newest first."""
    db = _db(db)
    purge_expired(db, now)
    allowed = read_projects(db)
    idx = idx or build_index(db)
    b = blocks(db)
    rows = db.fetchall("SELECT * FROM person_name_candidates WHERE expires_at > ?", (stamp(now),))
    stale: list[str] = []
    out: list[Shown] = []
    facts = _memory_facts(db, (e.get("m") for r in rows for e in _loads(r["evidence"], [])
                               if isinstance(e, dict)))
    for r in rows:
        if _not_new(normalise(r["display_name"]), idx, key, b) or r["name_key"] in b.names:
            stale.append(r["id"])
            continue
        mems, held = [], 0
        for e in _loads(r["evidence"], []):
            f = facts.get(e.get("m")) if isinstance(e, dict) else None
            if f is None:
                continue
            if f["project"] in allowed:
                mems.append({**e, "project": f["project"]})
            else:
                held += 1
        if not _qualifies(mems):
            continue
        out.append(Shown(r["id"], r["display_name"], mems, held, r["first_seen"], r["last_seen"],
                         r["expires_at"], r["qualified_at"], r["digested_at"]))
    if stale:
        marks = ", ".join("?" for _ in stale)
        db.execute(f"DELETE FROM person_name_candidates WHERE id IN ({marks})", tuple(stale))
    out.sort(key=lambda s: s.last_seen, reverse=True)
    return out


# ── owner reads ──────────────────────────────────────────────────────────


def owner_list(db=None, now: Optional[datetime] = None) -> dict[str, Any]:
    """GET /api/people-ng/owner/name-candidates."""
    db = _db(db)
    idx = build_index(db)
    cands = []
    for s in shown(db, now, key=key_or_none(), idx=idx):
        evidence = sorted(s.memories, key=lambda e: str(e.get("at") or ""), reverse=True)
        cands.append({
            "id": s.id, "name": s.name, "memories": len(s.memories), "sessions": s.sessions,
            "first_seen": _iso(s.first_seen), "last_seen": _iso(s.last_seen),
            "forget_on": _iso(s.expires_at), "could_be": could_be(s.name, idx), "held": s.held,
            "evidence": [{"ref": f"mem:{e['m']}", "project": e["project"], "date": _iso(e["at"]),
                          "url": f"/api/knowledge/node/mem:{e['m']}"} for e in evidence],
        })
    st = load_state(db)
    return {"candidates": cands,
            "scan": {"last_run_at": _iso(st.get("last_run_at")),
                     "outcome": st.get("last_outcome"), "counts": st.get("last_counts") or {}},
            "projects": {"confirmed_at": _iso(st.get("projects_confirmed_at")),
                         "read": len(read_projects(db))}}


def owner_projects(db=None) -> dict[str, Any]:
    """GET …/name-scan/projects: every project with an active memory (counts
    only), what is ticked, what the one-time list pre-ticks."""
    db = _db(db)
    names = {r["id"]: r["name"] for r in db.fetchall("SELECT id, name FROM projects")}
    counts = {r["project"]: r["n"] for r in db.fetchall(
        "SELECT project, COUNT(*) AS n FROM agent_memory WHERE confidence > 0.1 "
        "AND project IS NOT NULL GROUP BY project")}
    no_project = db.fetchone("SELECT COUNT(*) AS n FROM agent_memory WHERE confidence > 0.1 "
                             "AND project IS NULL")["n"]
    read = read_projects(db)
    st = load_state(db)
    confirmed = st.get("projects_confirmed_at")
    suggested = suggested_projects(db)
    slugs = set(counts) | read
    rows = [{"slug": s, "name": names.get(s) or s, "memories": int(counts.get(s, 0)),
             "read": s in read, "suggested": s in suggested} for s in slugs]
    # Before the one-time tick the suggestion is what is shown ticked.
    rows.sort(key=lambda p: (not (p["read"] if confirmed else p["suggested"]),
                             -p["memories"], p["slug"]))
    return {"confirmed_at": _iso(confirmed), "projects": rows, "no_project_memories": int(no_project)}


def owner_projects_put(slugs: Iterable[str], *, writer: str, db=None,
                       now: Optional[datetime] = None) -> dict[str, Any]:
    """PUT …/name-scan/projects: the owner's ticks replace the allowlist."""
    db = _db(db)
    want = sorted({str(s).strip() for s in slugs if str(s).strip()})
    known = {r["id"] for r in db.fetchall("SELECT id FROM projects")}
    unknown = [s for s in want if s not in known]
    if unknown:
        raise ValueError(f"Unknown project: {', '.join(unknown)}")
    with db.write() as conn:
        conn.execute("DELETE FROM person_name_scan_rules WHERE kind = ?", (READ_PROJECT,))
        for s in want:
            conn.execute("INSERT INTO person_name_scan_rules (id, kind, key, reason, writer) "
                         "VALUES (?, ?, ?, 'owner', ?)",
                         ("nsr_" + uuid.uuid4().hex[:12], READ_PROJECT, s, writer))
        conn.execute("UPDATE person_name_scan_state SET projects_confirmed_at = ? WHERE id = 1",
                     (stamp(now),))
    _close_todo(SETUP_EVENT_ID, "projects ticked")
    return owner_projects(db)


# ── owner actions ────────────────────────────────────────────────────────


class CandidateGone(LookupError):
    """No such candidate (decided, forgotten or expired)."""


def _candidate(db, cid: str, now: Optional[datetime] = None) -> dict:
    row = db.fetchone("SELECT id, name_key, display_name FROM person_name_candidates "
                      "WHERE id = ? AND expires_at > ?", (cid, stamp(now)))
    if not row:
        raise CandidateGone("No such name — it was decided, forgotten or has expired.")
    return row


def owner_add(cid: str, relation: str, *, writer: str, db=None,
              now: Optional[datetime] = None) -> dict[str, Any]:
    """Add: person_add with the owner's work / friend / family choice (which
    files the survey todo for a work contact), then the candidate goes."""
    db = _db(db)
    if relation not in ADD_RELATIONS:
        raise ValueError(f"relation is one of {', '.join(ADD_RELATIONS)}.")
    row = _candidate(db, cid, now)
    from okuro.peer.persons import _slugify, person_add

    person_add(row["display_name"], relation_type=ADD_RELATIONS[relation], origin=writer)
    db.execute("DELETE FROM person_name_candidates WHERE id = ?", (cid,))
    close_digest_if_done(db, now)
    return {"person_id": _slugify(row["display_name"]), "added": True}


def owner_dismiss(cid: str, reason: str, *, writer: str, db=None,
                  now: Optional[datetime] = None) -> dict[str, Any]:
    """Not a person / Never ask: only the fingerprint stays."""
    db = _db(db)
    if reason not in DISMISS_REASONS:
        raise ValueError(f"reason is one of {', '.join(sorted(DISMISS_REASONS))}.")
    row = _candidate(db, cid, now)
    with db.write() as conn:
        conn.execute("INSERT OR IGNORE INTO person_name_scan_rules (id, kind, key, reason, writer) "
                     "VALUES (?, ?, ?, ?, ?)",
                     ("nsr_" + uuid.uuid4().hex[:12], BLOCK_NAME, row["name_key"], reason, writer))
        conn.execute("DELETE FROM person_name_candidates WHERE id = ?", (cid,))
    close_digest_if_done(db, now)
    return {"dismissed": True, "reason": reason}


def owner_forget_all(db=None, now: Optional[datetime] = None) -> dict[str, int]:
    db = _db(db)
    n = db.execute("DELETE FROM person_name_candidates").rowcount or 0
    close_digest_if_done(db, now)
    return {"forgotten": n}


# ── todos: the setup todo and the digest's close ─────────────────────────


def _close_todo(source_event_id_like: str, reason: str) -> int:
    """Close the open todo(s) whose source_event_id matches. Never raises."""
    try:
        from okuro.sense.todos import todo_update

        rows = _db().fetchall("SELECT id FROM todos WHERE source_event_id LIKE ? "
                              "AND status IN ('open', 'doing')", (source_event_id_like,))
        for r in rows:
            todo_update(r["id"], status="done", reason=reason)
        return len(rows)
    except Exception:  # noqa: BLE001
        log.warning("name todo not closed (%s)", reason)
        return 0


def close_digest_if_done(db=None, now: Optional[datetime] = None) -> int:
    """The open digest todo closes once no name is left to decide."""
    db = _db(db)
    if not db.fetchone("SELECT 1 FROM todos WHERE source_event_id LIKE ? "
                       "AND status IN ('open', 'doing')", (DIGEST_EVENT_PREFIX + "%",)):
        return 0
    if shown(db, now, key=key_or_none()):
        return 0
    return _close_todo(DIGEST_EVENT_PREFIX + "%", "no names left")


def file_setup_todo() -> Optional[dict]:
    """The one-time "tick the projects" todo — filed once, ever (looked up
    across every status). Never raises."""
    try:
        from okuro.sense.todos import todo_add

        if _db().fetchone("SELECT 1 FROM todos WHERE source_event_id = ?", (SETUP_EVENT_ID,)):
            return None
        return todo_add("Pick the projects okuro may read for new names", detail=DIALOG_PATH,
                        priority=3, project=PROJECT, source="system",
                        source_event_id=SETUP_EVENT_ID, context={"kind": "name_scan_setup"})
    except Exception:  # noqa: BLE001
        log.warning("name setup todo not filed")
        return None


def block_skipped_title(n: int) -> str:
    who = "One deleted person" if n == 1 else f"{n} deleted people"
    return f"{who} could not be blocked from being proposed again — check the keyring"


def file_block_skipped_todo() -> Optional[dict]:
    """person_erase could not block an erased name (owner decision D4, review
    fe879606 m5): ONE todo that names nobody — no name, no person id; a second
    skip while it is open counts on it, never files another. Never raises."""
    try:
        from okuro.sense.todos import todo_add, todo_update

        row = _db().fetchone("SELECT id, context FROM todos WHERE source_event_id = ? "
                             "AND status IN ('open', 'doing')", (BLOCK_SKIPPED_EVENT_ID,))
        if row:
            ctx = _loads(row["context"], {})
            ctx = ctx if isinstance(ctx, dict) else {}
            n = int(ctx.get("count") or 1) + 1
            return todo_update(row["id"], title=block_skipped_title(n), context={**ctx, "count": n})
        return todo_add(
            block_skipped_title(1),
            detail=(f"When a person was erased, okuro could not read its keyring secret "
                    f"{KEY_NAME}, so the erased name could not be blocked: the new-names "
                    f"finder may propose it again. Check that the keyring can be read; if the "
                    f"name comes back, choose Never ask."),
            priority=4, project=PROJECT, source="system", source_event_id=BLOCK_SKIPPED_EVENT_ID,
            context={"kind": "name_block_skipped", "count": 1})
    except Exception:  # noqa: BLE001 — a todo must never fail the erase
        log.warning("name block todo not filed")
        return None


# ── hooks: person_add and person_erase ───────────────────────────────────


def on_person_added() -> int:
    """After person_add's commit: every candidate that is now a known name
    goes (the sweep in :func:`shown`). Never raises."""
    try:
        db = _db()
        before = db.fetchone("SELECT COUNT(*) AS n FROM person_name_candidates")["n"]
        if not before:
            return 0
        idx = build_index(db)
        stale = [r["id"] for r in db.fetchall("SELECT id, display_name FROM person_name_candidates")
                 if is_known(normalise(r["display_name"]), idx)]
        if stale:
            marks = ", ".join("?" for _ in stale)
            db.execute(f"DELETE FROM person_name_candidates WHERE id IN ({marks})", tuple(stale))
        return len(stale)
    except Exception:  # noqa: BLE001 — a candidate sweep must never fail the add
        log.warning("name candidates not swept after an add")
        return 0


def erase_names(conn, names: Iterable[str], key: Optional[bytes], *,
                writer: str = "person_erase") -> dict[str, int]:
    """Inside person_erase's transaction: delete every candidate an erased
    name matches, and block the name — full name, first + last, and each
    token alone (owner decision D4: an erased person is never proposed
    again). Without the key the candidates still go; the block cannot be
    written (``name_block_skipped``: person_erase files
    :func:`file_block_skipped_todo` after its commit)."""
    idx = Index()
    for n in names:
        idx.add_known(n, hint=False)
    stale = [r["id"] for r in conn.execute(
        "SELECT id, display_name FROM person_name_candidates").fetchall()
        if is_known(normalise(r["display_name"]), idx)]
    for cid in stale:
        conn.execute("DELETE FROM person_name_candidates WHERE id = ?", (cid,))
    out = {"person_name_candidates": len(stale), "person_name_scan_rules": 0}
    if key is None:
        out["name_block_skipped"] = 1
        return out
    keys: set[tuple[str, str]] = set()
    for n in names:
        toks = tokens(n)
        if not toks:
            continue
        keys.add((BLOCK_NAME, " ".join(toks)))
        if len(toks) > 1:
            keys.add((BLOCK_NAME, f"{toks[0]} {toks[-1]}"))
        keys |= {(BLOCK_TOKEN, t) for t in toks}
    for kind, norm in sorted(keys):
        cur = conn.execute("INSERT OR IGNORE INTO person_name_scan_rules (id, kind, key, reason, "
                           "writer) VALUES (?, ?, ?, 'erased', ?)",
                           ("nsr_" + uuid.uuid4().hex[:12], kind, fingerprint(norm, key), writer))
        out["person_name_scan_rules"] += cur.rowcount or 0
    return out


__all__ = ["ADD_RELATIONS", "BLOCK_SKIPPED_EVENT_ID", "Blocks", "CandidateGone", "DIALOG_PATH",
           "DIGEST_EVENT_PREFIX",
           "DISMISS_REASONS", "DROP_REASONS", "EVIDENCE_MAX", "Index", "KEY_NAME",
           "NameKeyUnavailable", "SETUP_EVENT_ID", "Shown", "TTL_DAYS", "blocks", "build_index",
           "block_skipped_title", "close_digest_if_done", "could_be", "erase_names",
           "file_block_skipped_todo", "file_setup_todo", "fingerprint",
           "fingerprint_key", "is_blocked", "is_known", "key_or_none", "load_state",
           "normalise", "on_person_added", "owner_add", "owner_dismiss", "owner_forget_all",
           "owner_list", "owner_projects", "owner_projects_put", "purge_expired",
           "read_projects", "record", "save_state", "screen", "session_key", "shape_ok",
           "shown", "stamp", "suggested_projects", "tokens"]
