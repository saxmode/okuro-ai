# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Roles are private until the owner releases them to public. The
#   release ledger (migration 236), the text a tree's migrations would ship,
#   and the two checks that refuse unreleased text: the pre-commit ROLES guard
#   (what a commit ADDS) and the export gate (everything a release ships).
# index: constants | body | shipped bodies | ledger | checks | baseline |
#   pending view | cli
# AGENT_HEADER_END -->
"""Role text reaches a repo only after the owner released it to public.

OWNER RULE 2026-11-03: "whenever roles are created, I need to release them
into public first. Only then they can go into the repo." A role — new, or a
changed text — lives in the store and works locally at once. A migration may
carry it only after the owner released THAT TEXT.

WHY A LEDGER AND NOT A WORD LIST. On 2026-11-02 two client-work roles and
wording that said who a client is reached the public repo. Every token gate
passed them: the leak was in what the text meant, not in a name. No list of
words can know that. Only the owner can, so the gate asks him, once per text.

WHY THE TEXT AND NOT THE ROLE ID. Part of that leak was new wording in roles
that already shipped. A release of "the role" would have covered it. So a
release binds to :func:`body_sha` over :data:`TEXT_COLUMNS`, and a changed text
is a new request.

WHAT "SHIPS" MEANS. :func:`shipped_bodies` applies a tree's migrations to an
empty store and reads the roles table — what a fresh install gets. No SQL is
parsed by hand, so an INSERT, an UPDATE and a REPLACE are all seen the same
way. Measured 2026-11-03: 1.7 s for 236 migrations.

TWO CHECKS, TWO QUESTIONS.

* pre-commit (``scan-staged``): does this commit ADD role text the owner has
  not released? Text already in HEAD is not this commit's doing, so one
  unreleased role never blocks every other commit that touches a migration.
* export gate (:func:`gate_findings`): does anything this release ships lack
  a release? All of it, fail closed.

Both FILE A REQUEST for what they refuse, so the refusal is the ask: the owner
finds it in his queue (human_queue kind ``role``) with the full text, the
words from his private token list it carries, and what changed since the last
release. Releasing is his tap on the roles page. Nothing here exposes a
release to an agent: no CLI verb, no MCP tool — only the web route the page
calls.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

#: The columns a role's text lives in. tier, model, tools and the runtime
#: columns cannot say who the owner works for; these can.
TEXT_COLUMNS = ("domain", "description", "prompt", "lean_prompt", "micro_prompt",
                "person_preset")

MIGRATIONS_REL = "src/okuro/db/migrations"

STATES = ("requested", "released", "declined", "superseded")


# ── body ────────────────────────────────────────────────────────────────


def body_of(row: dict) -> dict:
    """The text columns of a role row, ``None`` read as empty."""
    return {c: (row.get(c) or "") for c in TEXT_COLUMNS}


def body_sha(body: dict) -> str:
    """One hash per text: what a release binds to."""
    canon = json.dumps([body.get(c) or "" for c in TEXT_COLUMNS], ensure_ascii=False)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


# ── what a tree's migrations ship ─────────────────────────────────────────


def shipped_bodies(migrations_dir: Path) -> dict[str, dict]:
    """``{role_id: body + sha}`` — the roles a fresh install of this tree gets.

    An empty or missing directory ships nothing. A migration that fails to
    apply raises: a check that cannot see what ships must not pass.
    """
    from okuro.db.sqlite import SQLiteDB

    migrations_dir = Path(migrations_dir)
    if not migrations_dir.is_dir() or not any(migrations_dir.glob("*.sql")):
        return {}
    cols = ", ".join(TEXT_COLUMNS)
    with tempfile.TemporaryDirectory(prefix="okuro-role-release-") as tmp:
        db = SQLiteDB(Path(tmp) / "fresh.db")
        try:
            db.migrate(migrations_dir)
            has_roles = db.fetchone(
                "SELECT 1 AS x FROM sqlite_master WHERE type = 'table' AND name = 'roles'")
            rows = db.fetchall(f"SELECT role_id, {cols} FROM roles") if has_roles else []
        finally:
            close = getattr(db, "close", None)
            if close:
                close()
    out: dict[str, dict] = {}
    for r in rows:
        body = body_of(r)
        out[r["role_id"]] = {**body, "sha": body_sha(body)}
    return out


def _git(repo: Path, *args: str, binary: bool = False):
    res = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=True)
    return res.stdout if binary else res.stdout.decode("utf-8")


def _materialize(repo: Path, dest: Path, *, ref: str | None) -> Path:
    """Write the migration files of ``ref`` (or of the index when ``None``)."""
    dest.mkdir(parents=True, exist_ok=True)
    if ref is None:
        listing = _git(repo, "ls-files", "-s", "-z", "--", MIGRATIONS_REL)
        entries = [(e.split("\t", 1)[0].split()[1], e.split("\t", 1)[1])
                   for e in listing.split("\0") if e]
    else:
        try:
            listing = _git(repo, "ls-tree", "-r", "-z", ref, "--", MIGRATIONS_REL)
        except subprocess.CalledProcessError:  # unborn HEAD: nothing shipped yet
            return dest
        entries = [(e.split("\t", 1)[0].split()[2], e.split("\t", 1)[1])
                   for e in listing.split("\0") if e]
    for sha, path in entries:
        if path.endswith(".sql"):
            (dest / Path(path).name).write_bytes(_git(repo, "cat-file", "blob", sha, binary=True))
    return dest


# ── ledger ──────────────────────────────────────────────────────────────


def _db(db=None):
    if db is not None:
        return db
    from okuro.db import get_db

    return get_db()


def is_released(db, role_id: str, sha: str) -> bool:
    row = db.fetchone(
        "SELECT 1 AS x FROM role_releases WHERE role_id = ? AND body_sha = ? AND state = 'released'",
        (role_id, sha))
    return row is not None


def file_request(db, role_id: str, body: dict, *, by: str, line: str) -> str:
    """Ask the owner to release this text. Returns the row's state after.

    Idempotent per text: the same text asked twice is one request. A request
    for a NEW text supersedes the role's older unanswered one, so the queue
    shows one row per role — the text that would ship now. A text the owner
    declined stays declined: asking again is not a new question.
    """
    sha = body.get("sha") or body_sha(body)
    row = db.fetchone("SELECT state FROM role_releases WHERE role_id = ? AND body_sha = ?",
                      (role_id, sha))
    if row is not None and row["state"] != "superseded":
        return row["state"]
    db.execute(
        "UPDATE role_releases SET state = 'superseded' "
        "WHERE role_id = ? AND state = 'requested' AND body_sha != ?", (role_id, sha))
    if row is not None:
        db.execute(
            "UPDATE role_releases SET state = 'requested', requested_at = datetime('now'), "
            "requested_by = ?, request_line = ? WHERE role_id = ? AND body_sha = ?",
            (by, line, role_id, sha))
    else:
        db.execute(
            "INSERT INTO role_releases (role_id, body_sha, state, "
            + ", ".join(TEXT_COLUMNS)
            + ", requested_by, request_line) VALUES (?, ?, 'requested', "
            + ", ".join("?" for _ in TEXT_COLUMNS) + ", ?, ?)",
            (role_id, sha, *(body.get(c) or "" for c in TEXT_COLUMNS), by, line))
    return "requested"


class ReleaseRefused(ValueError):
    """The decision names a text nobody asked about, or one already decided."""


def decide(db, role_id: str, sha: str, *, release: bool, actor: str, note: str = "") -> dict:
    """The owner's answer on one requested text: release it, or keep it private.

    Only the web route behind the roles page calls this. A text must be
    ``requested`` (or ``declined``, to change his mind) — the sha is the one
    the page showed him, so a release can never cover text he did not read.
    """
    row = db.fetchone("SELECT state FROM role_releases WHERE role_id = ? AND body_sha = ?",
                      (role_id, sha))
    if row is None:
        raise ReleaseRefused(f"no release request for {role_id} with that text")
    if row["state"] not in ("requested", "declined"):
        raise ReleaseRefused(f"{role_id}: this text is already {row['state']}")
    state = "released" if release else "declined"
    db.execute(
        "UPDATE role_releases SET state = ?, decided_at = datetime('now'), decided_by = ?, "
        "decision_note = ? WHERE role_id = ? AND body_sha = ?",
        (state, actor, note, role_id, sha))
    return {"role_id": role_id, "body_sha": sha, "state": state}


# ── checks ──────────────────────────────────────────────────────────────


def unreleased(db, bodies: dict[str, dict]) -> list[dict]:
    """The bodies with no ``released`` row, as ``[{role_id, sha, body}]``."""
    out = []
    for rid in sorted(bodies):
        b = bodies[rid]
        if not is_released(db, rid, b["sha"]):
            out.append({"role_id": rid, "sha": b["sha"], "body": b})
    return out


def _request_all(db, missing: list[dict], *, by: str, line: str) -> list[dict]:
    for m in missing:
        m["state"] = file_request(db, m["role_id"], m["body"], by=by, line=line)
    return missing


def check_staged(repo: Path, db=None) -> tuple[list[dict], list[str]]:
    """Role text the staged commit ADDS that the owner has not released.

    Returns ``(unreleased, changed_migration_files)``; both empty when the
    commit touches no migration. Each unreleased text gets a request.
    """
    repo = Path(repo)
    changed = [p for p in _git(repo, "diff", "--cached", "--name-only", "--", MIGRATIONS_REL).split("\n")
               if p.endswith(".sql")]
    if not changed:
        return [], []
    with tempfile.TemporaryDirectory(prefix="okuro-role-scan-") as tmp:
        staged = shipped_bodies(_materialize(repo, Path(tmp) / "staged", ref=None))
        head = shipped_bodies(_materialize(repo, Path(tmp) / "head", ref="HEAD"))
    added = {rid: b for rid, b in staged.items() if (head.get(rid) or {}).get("sha") != b["sha"]}
    db = _db(db)
    missing = unreleased(db, added)
    if missing:
        names = ", ".join(Path(p).name for p in changed)
        _request_all(db, missing, by=_actor(repo), line=f"a commit adds this text ({names})")
    return missing, changed


def gate_findings(root: Path, db=None) -> list[tuple[str, str]]:
    """The export gate: ``[(role_id, why)]`` for every shipped text without a
    release. Fail closed — an unreadable ledger is a finding, not a pass."""
    try:
        bodies = shipped_bodies(Path(root) / MIGRATIONS_REL)
        db = _db(db)
        missing = unreleased(db, bodies)
        _request_all(db, missing, by="release export", line="the next release would ship this text")
    except Exception as exc:  # noqa: BLE001 — a gate that cannot look must refuse
        return [("(roles)", f"could not check role releases: {exc}")]
    return [(m["role_id"], "its text is not released to public — the request is in the owner's queue")
            for m in missing]


def _actor(repo: Path) -> str:
    try:
        branch = _git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip()
    except subprocess.CalledProcessError:
        branch = ""
    return f"commit on {branch}" if branch else "commit"


# ── baseline: what is public already ─────────────────────────────────────


def baseline_from_public(public_repo: Path, db=None, *, ref: str = "origin/main") -> dict:
    """Record the role text the PUBLIC repo already ships as released.

    It can only release what is already public: ``public_repo`` must be a
    clone of the release repo, and the text is read from its ``ref`` tree, never
    from a working copy. Text already released is left alone.
    """
    from okuro.release.manifest import RELEASE_REPO_URL

    public_repo = Path(public_repo)
    url = _git(public_repo, "remote", "get-url", "origin").strip()
    if url.rstrip("/").removesuffix(".git") != RELEASE_REPO_URL.removesuffix(".git"):
        raise ReleaseRefused(f"{public_repo} is not a clone of the public release repo ({url})")
    commit = _git(public_repo, "rev-parse", "--short", ref).strip()
    with tempfile.TemporaryDirectory(prefix="okuro-role-baseline-") as tmp:
        bodies = shipped_bodies(_materialize(public_repo, Path(tmp) / "public", ref=ref))
    db = _db(db)
    added = 0
    for rid, b in sorted(bodies.items()):
        if is_released(db, rid, b["sha"]):
            continue
        db.execute(
            "INSERT OR REPLACE INTO role_releases (role_id, body_sha, state, "
            + ", ".join(TEXT_COLUMNS)
            + ", requested_by, request_line, decided_at, decided_by) VALUES (?, ?, 'released', "
            + ", ".join("?" for _ in TEXT_COLUMNS)
            + ", 'baseline', 'already public', datetime('now'), ?)",
            (rid, b["sha"], *(b[c] for c in TEXT_COLUMNS), f"baseline: public repo at {commit}"))
        added += 1
    return {"public_roles": len(bodies), "recorded": added, "commit": commit}


# ── the owner's view of what waits ──────────────────────────────────────


def _private_words(text: str) -> list[str]:
    try:
        from okuro.cli import guard_content as gc

        rx = gc.compile_tokens(gc.load_tokens())
        if rx is None:
            return []
        return sorted({m.group(0).lower() for m in gc.find_tokens(text, rx, gc.compile_phrase_exceptions())})
    except Exception:  # noqa: BLE001 — a missing token list hides no text; the text is shown
        return []


def pending(db=None) -> list[dict]:
    """Every text waiting on the owner, with what he needs to decide:
    the full text, what changed since the role's last released text, and the
    words from his private token list it carries."""
    db = _db(db)
    rows = db.fetchall("SELECT * FROM role_releases WHERE state = 'requested' ORDER BY requested_at, role_id")
    out = []
    for r in rows:
        body = body_of(r)
        prev = db.fetchone(
            "SELECT * FROM role_releases WHERE role_id = ? AND state = 'released' "
            "ORDER BY decided_at DESC LIMIT 1", (r["role_id"],))
        changes = []
        if prev is not None:
            pb = body_of(prev)
            for c in TEXT_COLUMNS:
                if pb[c] != body[c]:
                    diff = list(difflib.unified_diff(pb[c].splitlines(), body[c].splitlines(),
                                                     lineterm="", n=1))[2:]
                    changes.append({"column": c, "diff": diff})
        out.append({
            "role_id": r["role_id"],
            "body_sha": r["body_sha"],
            "body": body,
            "requested_at": r["requested_at"],
            "requested_by": r["requested_by"],
            "request_line": r["request_line"],
            "new_role": prev is None,
            "changes": changes,
            "private_words": _private_words("\n".join(body.values())),
        })
    return out


# ── cli (the pre-commit hook calls this) ─────────────────────────────────


def _store_exists() -> bool:
    from okuro.db.engine import okuro_home

    return (okuro_home() / "okuro.db").exists()


#: ``scan-staged`` exit codes. The hook words its refusal by the code, so
#: the two refusals cannot be told apart by anything else: UNRELEASED means
#: requests were filed and the remedy is the owner's release; CHECK_FAILED
#: means the scan could not read what the commit ships and the remedy is
#: whatever the error names. Before the split both were 1, and a migration
#: numbering gap printed "Each text above is now a request in his queue"
#: over an error with no request behind it (todo ac9c2d0d, 2026-11-24).
UNRELEASED = 1
USAGE = 2
CHECK_FAILED = 3


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if args[:1] != ["scan-staged"]:
        print("usage: python -m okuro.roles.release scan-staged", file=sys.stderr)
        return USAGE
    if not _store_exists():
        # No store, no owner ledger: this machine holds no private roles.
        print("okuro-git-guard: ROLES check inactive — no okuro store on this machine", file=sys.stderr)
        return 0
    try:
        missing, changed = check_staged(Path.cwd())
    except Exception as exc:  # noqa: BLE001 — fail closed
        print(f"could not check role releases: {exc}")
        return CHECK_FAILED
    if not missing:
        return 0
    for m in missing:
        print(f"  {m['role_id']}: text not released to public (request {m['state']})")
    return UNRELEASED


if __name__ == "__main__":
    sys.exit(main())
