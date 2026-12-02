# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro secret scrub — redact secret values ALREADY stored before the
#   redaction seam existed: okuro.db transcript tables, okuro's transcript/log
#   files, Claude CLI session files. Dry-run by default; reports counts and
#   key NAMES only, never a value.
# index: constants | Matcher | DbStore + DB_STORES | FileStore + stores |
#   Report | scan/apply DB | scan/apply files | _scrub_archive | residue audits | run
# AGENT_HEADER_END -->
"""Redact secret values that were stored before :mod:`okuro.keyring.redact`.

Owner rulings (2026-10-14): redact stored values in place as
``[secret:<name>]`` in okuro's local stores AND in Claude CLI's own files under
``~/.claude/projects``; map every hit to a key NAME and say whether it reached
a cloud model, so the owner can rotate.

WHAT IT NEVER DOES
* print, log, hash, measure or write a value — the report carries counts and
  key names only;
* make a backup of a row or file holding a value (that would be a new leak) —
  the safety net is dry-run first, apply, then a re-audit that must be 0;
* delete a row or a file — redaction rewrites values only;
* touch a file modified in the last ``min_age_s`` seconds (an active session
  may be appending) — those are listed as skipped, to be rerun later;
* touch a file outside the store roots, or follow a symlink.

THE VALUE SET is the redaction seam's own (``redact._SECRETS``): every keyring
value of at least ``MIN_LEN`` characters that is not plain configuration, in
raw and JSON-escaped form. One snapshot is taken per run.

JSON STAYS VALID. A JSON text (``content_json``, a JSONL line, a JSON column)
is first redacted by splicing, which keeps every byte that is not a value; the
splice is accepted only if it parses to exactly the structural redaction of
the original. Otherwise the structural result is re-serialised in the
original's separator style. Every output is re-checked for residual values.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from okuro.keyring import redact as _redact

#: Providers whose model runs on this machine. Anything else is a cloud model.
LOCAL_PROVIDERS = frozenset(
    {"ollama", "vllm", "local", "llamacpp", "llama.cpp", "lmstudio", "okuro-local"}
)

#: Files younger than this may still be appended to by a live session.
DEFAULT_MIN_AGE_S = 30 * 60

#: Directories under the okuro home that are not transcript-class stores and
#: are never read by the residue audit either (binaries, models, clones, the
#: vault itself, an isolated CLI home with its own credentials).
RESIDUE_SKIP_DIRS = frozenset(
    {
        "keyring", "models", "hf", "comfyui", "comfyui-v038", "repos", "cortex",
        "corpora", "searxng", "cache", "voice-previews", "generations", "assets",
    }
)

_NOT_JSON = object()


def is_cloud(provider: Optional[str]) -> Optional[bool]:
    """True for a cloud model, False for a local one, None when unknown."""
    if not provider:
        return None
    return provider.strip().lower() not in LOCAL_PROVIDERS


# ── matching ─────────────────────────────────────────────────────────


class Matcher:
    """One run's value set. Holds values in memory only."""

    def __init__(self, names: dict[str, str]):
        self._names = dict(names)  # value form -> key name
        self._values = sorted(self._names, key=len, reverse=True)
        self._pattern = (
            re.compile("|".join(re.escape(v) for v in self._values)) if self._values else None
        )

    @classmethod
    def current(cls) -> "Matcher":
        _pattern, names = _redact._SECRETS.current()
        return cls(names)

    @property
    def size(self) -> int:
        return len(set(self._names.values()))

    def hit(self, s: Any) -> bool:
        # `in` per value is ~6x faster than the alternation regex (measured
        # 182 vs 29 MB/s on 63 forms); the regex only runs on a hit.
        if not isinstance(s, str) or len(s) < _redact.MIN_LEN or not self._values:
            return False
        return any(v in s for v in self._values)

    def found(self, s: Any) -> set[str]:
        if not self.hit(s):
            return set()
        return {self._names[m] for m in self._pattern.findall(s)}

    def sub(self, s: str) -> str:
        if not self.hit(s):
            return s
        return self._pattern.sub(lambda m: f"[secret:{self._names[m.group(0)]}]", s)

    def scrub_obj(self, obj: Any) -> Any:
        """Structural redaction — strings AND keys (a scrub leaves nothing)."""
        if isinstance(obj, str):
            return self.sub(obj)
        if isinstance(obj, dict):
            return {
                (self.sub(k) if isinstance(k, str) else k): self.scrub_obj(v)
                for k, v in obj.items()
            }
        if isinstance(obj, list):
            return [self.scrub_obj(v) for v in obj]
        return obj

    def scrub_text(self, s: Any) -> Any:
        """``s`` with every value replaced; JSON text stays valid JSON."""
        if not self.hit(s):
            return s
        head = s.lstrip()[:1]
        if head in ("{", "["):
            try:
                obj = json.loads(s)
            except ValueError:
                obj = _NOT_JSON
            if obj is not _NOT_JSON:
                want = self.scrub_obj(obj)
                spliced = self.sub(s)
                try:
                    if json.loads(spliced) == want and not self.hit(spliced):
                        return spliced
                except ValueError:
                    pass
                return _dumps_like(s, want)
        return self.sub(s)


def _dumps_like(original: str, obj: Any) -> str:
    """``obj`` serialised in ``original``'s separator style."""
    spaced = re.search(r'"\s*:\s', original) is not None
    out = json.dumps(
        obj,
        ensure_ascii=original.isascii(),
        separators=((", ", ": ") if spaced else (",", ":")),
    )
    lead = original[: len(original) - len(original.lstrip())]
    trail = original[len(original.rstrip()):]
    return lead + out + trail


# ── records ──────────────────────────────────────────────────────────


@dataclass
class Hit:
    """Where a key name was found. Never carries the value."""

    store: str
    group: str  # session id / task id / file
    names: set[str]
    ts: Optional[str]
    cloud: Optional[bool]


@dataclass
class StoreCount:
    scanned: int = 0  # rows or files read
    hit_units: int = 0  # rows / lines holding a value
    groups: set[str] = field(default_factory=set)  # sessions / tasks
    files: int = 0  # files holding a value (file stores)
    changed: int = 0  # rows / lines rewritten
    after: Optional[int] = None  # hit units left after apply
    skipped: list[str] = field(default_factory=list)  # files not touched
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "scanned": self.scanned,
            "hits": self.hit_units,
            "groups": len(self.groups),
            "files": self.files,
            "changed": self.changed,
            "after": self.after,
            "skipped": list(self.skipped),
            "errors": list(self.errors),
        }


@dataclass
class Report:
    applied: bool
    secrets: int = 0
    stores: dict[str, StoreCount] = field(default_factory=dict)
    hits: list[Hit] = field(default_factory=list)
    residue: dict[str, int] = field(default_factory=dict)  # location -> hit units
    notes: list[str] = field(default_factory=list)

    def store(self, name: str) -> StoreCount:
        return self.stores.setdefault(name, StoreCount())

    def rotation(self) -> list[dict[str, Any]]:
        """name | stores | sessions | reached cloud | last seen — names only."""
        by: dict[str, dict[str, Any]] = {}
        for h in self.hits:
            for n in h.names:
                row = by.setdefault(
                    n, {"name": n, "stores": set(), "sessions": set(), "cloud": set(), "last": None}
                )
                row["stores"].add(h.store)
                row["sessions"].add(h.group)
                row["cloud"].add(h.cloud)
                if h.ts and (row["last"] is None or h.ts > row["last"]):
                    row["last"] = h.ts
        out = []
        for n in sorted(by):
            r = by[n]
            if True in r["cloud"]:
                cloud = "yes"
            elif None in r["cloud"]:
                cloud = "unknown"
            else:
                cloud = "no"
            out.append(
                {
                    "name": n,
                    "stores": sorted(r["stores"]),
                    "sessions": len(r["sessions"]),
                    "reached_cloud": cloud,
                    "last_seen": r["last"],
                }
            )
        return out

    def as_dict(self) -> dict[str, Any]:
        return {
            "applied": self.applied,
            "secrets": self.secrets,
            "stores": {k: v.as_dict() for k, v in self.stores.items()},
            "residue": dict(self.residue),
            "rotation": self.rotation(),
            "notes": list(self.notes),
        }


def _norm_ts(value: Any) -> Optional[str]:
    """ISO-ish timestamp -> 'YYYY-MM-DD HH:MM' (UTC when zoned), else None."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")
    s = str(value).strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return s[:16].replace("T", " ") if re.match(r"\d{4}-\d\d-\d\d", s) else None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%d %H:%M")


# ── DB stores ────────────────────────────────────────────────────────


@dataclass(frozen=True)
class DbStore:
    label: str
    table: str
    group: str
    columns: tuple[str, ...]
    ts: Optional[str]
    provider_sql: Optional[str]  # one '?' = the group value
    # Set when the store's own provider does not decide it: a memory or a
    # report body is served back into every later session's model context.
    cloud: Optional[bool] = None


DB_STORES: tuple[DbStore, ...] = (
    DbStore(
        "agent_events", "agent_events", "session_id", ("text", "content_json"), "timestamp",
        "SELECT provider FROM agent_sessions WHERE session_id = ?",
    ),
    DbStore(
        "tool_invocations", "tool_invocations", "session_id", ("args", "result", "error"),
        "executed_at", "SELECT provider FROM sessions_inline WHERE id = ?",
    ),
    DbStore("task_events", "task_events", "task_id", ("body",), "created_at", None),
    DbStore(
        "view_packets", "sessions_inline", "id", ("ui_context_json",), "last_event_at",
        "SELECT provider FROM sessions_inline WHERE id = ?",
    ),
    # Agent-written brain rows: bootstrap / read_memory / artifact_get hand
    # them to later sessions, so a value here keeps reaching models.
    DbStore("agent_memory", "agent_memory", "id", ("content",), "created_at", None, cloud=True),
    DbStore("artifacts", "artifacts", "id", ("title", "summary", "body"), "updated_at", None, cloud=True),
)

_PAGE = 2000


def _columns(db, table: str) -> set[str]:
    try:
        return {r["name"] for r in db.fetchall(f"PRAGMA table_info({table})")}
    except Exception:  # noqa: BLE001
        return set()


def _scan_db_store(db, st: DbStore, m: Matcher, report: Report, provider_of) -> list[int]:
    """Read-only. Returns the rowids holding a value."""
    count = report.store(st.label)
    have = _columns(db, st.table)
    cols = [c for c in st.columns if c in have]
    if not cols:
        count.errors.append(f"table {st.table} or its columns missing")
        return []
    ts = st.ts if st.ts in have else "NULL"
    sel = ", ".join(f'"{c}"' for c in cols)
    sql = (
        f'SELECT rowid AS _rid, "{st.group}" AS _grp, {ts} AS _ts, {sel} '
        f"FROM {st.table} WHERE rowid > ? ORDER BY rowid LIMIT ?"
    )
    rowids: list[int] = []
    last = 0
    while True:
        rows = db.fetchall(sql, (last, _PAGE))
        if not rows:
            break
        for r in rows:
            last = r["_rid"]
            count.scanned += 1
            names: set[str] = set()
            for c in cols:
                names |= m.found(r[c])
            if names:
                rowids.append(r["_rid"])
                count.hit_units += 1
                grp = str(r["_grp"])
                count.groups.add(grp)
                cloud = st.cloud if st.cloud is not None else is_cloud(provider_of(st, grp))
                report.hits.append(Hit(st.label, grp, names, _norm_ts(r["_ts"]), cloud))
    return rowids


def _has_trigger(db, name: str) -> bool:
    return bool(
        db.fetchone("SELECT 1 AS x FROM sqlite_master WHERE type='trigger' AND name=?", (name,))
    )


def _apply_db_store(db, st: DbStore, m: Matcher, rowids: list[int], report: Report) -> None:
    """Rewrite the rows in ONE writer transaction under okuro's write lock."""
    count = report.store(st.label)
    if not rowids:
        count.after = 0
        return
    cols = [c for c in st.columns if c in _columns(db, st.table)]
    fts_manual = st.table == "agent_events" and not _has_trigger(db, "agent_events_fts_au")
    sel = ", ".join(f'"{c}"' for c in cols)
    # Freed cells are zeroed instead of left readable in the page.
    prev = db.fetchone("PRAGMA secure_delete")
    db.execute("PRAGMA secure_delete = ON")
    text_changed: list[int] = []
    try:
        _rewrite(db, st, m, rowids, cols, sel, fts_manual, count, text_changed)
    finally:
        if prev is not None:
            db.execute(f"PRAGMA secure_delete = {int(list(prev.values())[0])}")
    if st.table == "agent_events" and text_changed:
        _check_fts(db, text_changed, report)


def _rewrite(db, st, m, rowids, cols, sel, fts_manual, count, text_changed) -> None:
    left = 0
    with db.write() as conn:
        for rid in rowids:
            row = conn.execute(
                f"SELECT {sel}, rowid AS _rid FROM {st.table} WHERE rowid = ?", (rid,)
            ).fetchone()
            if row is None:
                continue
            new = {c: m.scrub_text(row[c]) for c in cols}
            changed = {c: v for c, v in new.items() if v != row[c]}
            if changed:
                if fts_manual and "text" in changed:
                    old = conn.execute(
                        "SELECT text, session_id, type FROM agent_events WHERE rowid = ?", (rid,)
                    ).fetchone()
                    conn.execute(
                        "INSERT INTO agent_events_fts(agent_events_fts, rowid, text, session_id, type) "
                        "VALUES ('delete', ?, ?, ?, ?)",
                        (rid, old["text"], old["session_id"], old["type"]),
                    )
                sets = ", ".join(f'"{c}" = ?' for c in changed)
                conn.execute(
                    f"UPDATE {st.table} SET {sets} WHERE rowid = ?", (*changed.values(), rid)
                )
                if fts_manual and "text" in changed:
                    cur = conn.execute(
                        "SELECT text, session_id, type FROM agent_events WHERE rowid = ?", (rid,)
                    ).fetchone()
                    conn.execute(
                        "INSERT INTO agent_events_fts(rowid, text, session_id, type) VALUES (?, ?, ?, ?)",
                        (rid, cur["text"], cur["session_id"], cur["type"]),
                    )
                if "text" in changed:
                    text_changed.append(rid)
                count.changed += 1
            # Verify inside the transaction, against what is now stored.
            now = conn.execute(f"SELECT {sel} FROM {st.table} WHERE rowid = ?", (rid,)).fetchone()
            if any(m.hit(now[c]) for c in cols):
                left += 1
    count.after = left


def _checkpoint(db, report: Report) -> None:
    """Move the rewritten pages into the main file so the WAL stops holding
    the pre-scrub images. TRUNCATE needs no reader in the way; when one is,
    SQLite does what it can and the note says so."""
    try:
        r = db.fetchone("PRAGMA wal_checkpoint(TRUNCATE)")
        vals = list(r.values()) if r else []
        busy = bool(vals and vals[0])
        report.notes.append(
            "wal_checkpoint(TRUNCATE): " + ("busy — a reader held it; rerun later" if busy else "done")
        )
    except Exception as exc:  # noqa: BLE001
        report.notes.append(f"wal_checkpoint failed: {type(exc).__name__}")


def _check_fts(db, rowids: list[int], report: Report) -> None:
    """Every rewritten text is findable through the index by its placeholder."""
    found = 0
    for i in range(0, len(rowids), 500):
        chunk = rowids[i : i + 500]
        marks = ",".join("?" * len(chunk))
        r = db.fetchone(
            "SELECT count(*) AS n FROM agent_events_fts WHERE agent_events_fts MATCH 'secret' "
            f"AND rowid IN ({marks})",
            tuple(chunk),
        )
        found += int(r["n"]) if r else 0
    if found != len(rowids):
        report.notes.append(
            f"agent_events_fts: {found} of {len(rowids)} rewritten rows found by 'secret'"
        )
    else:
        report.notes.append(f"agent_events_fts: all {found} rewritten rows re-indexed")


# ── file stores ──────────────────────────────────────────────────────


@dataclass(frozen=True)
class FileStore:
    label: str
    root: Path
    include: tuple[str, ...]  # fnmatch patterns on the path relative to root
    exclude: tuple[str, ...] = ()
    # (path, parsed line or None, file context) -> provider name
    provider: Callable[[Path, Optional[dict], dict], Optional[str]] = lambda p, line, ctx: None
    cloud_override: Optional[bool] = None  # e.g. logs never were model context

    def files(self) -> Iterable[Path]:
        if not self.root.is_dir():
            return
        root = self.root.resolve()
        for dp, dns, fns in os.walk(root, followlinks=False):
            dns.sort()
            for fn in sorted(fns):
                p = Path(dp) / fn
                rel = p.relative_to(root).as_posix()
                if not any(fnmatch.fnmatchcase(rel, pat) for pat in self.include):
                    continue
                if any(fnmatch.fnmatchcase(rel, pat) for pat in self.exclude):
                    continue
                if p.is_symlink() or not p.is_file():
                    continue
                yield p


def _line_provider(line: Optional[dict], ctx: dict) -> Optional[str]:
    """Orchestrator activity: a subtask_start row names the CLI of its subtask."""
    if not line:
        return ctx.get("task_provider")
    sub = line.get("subtask_id")
    if line.get("type") == "subtask_start" and line.get("cmd"):
        ctx.setdefault("cmds", {})[sub] = str(line["cmd"])
    return ctx.get("cmds", {}).get(sub) or ctx.get("task_provider")


def _task_provider(task_dir: Path) -> Optional[str]:
    """The first provider a task's plan names (``provider: <x>``), else None."""
    for name in ("plan.yaml", "task.yaml"):
        p = task_dir / name
        try:
            for raw in p.read_text(encoding="utf-8", errors="replace").splitlines():
                mt = re.match(r"\s*provider:\s*['\"]?([\w.\-]+)", raw)
                if mt:
                    return mt.group(1)
        except OSError:
            continue
    return None


def okuro_file_stores(home: Path, inline_provider: Callable[[str], Optional[str]]) -> list[FileStore]:
    tasks = home / "orchestrator" / "tasks"

    def activity_provider(path: Path, line: Optional[dict], ctx: dict) -> Optional[str]:
        ctx.setdefault("task_provider", _task_provider(path.parent))
        return _line_provider(line, ctx)

    def task_log_provider(path: Path, line: Optional[dict], ctx: dict) -> Optional[str]:
        if "task_provider" not in ctx:
            rel = path.relative_to(tasks.resolve()) if path.is_relative_to(tasks.resolve()) else None
            ctx["task_provider"] = _task_provider(tasks / rel.parts[0]) if rel else None
        return ctx["task_provider"]

    return [
        FileStore(
            "inline_transcripts", home / "sessions", ("*.jsonl",), ("*/*",),
            provider=lambda p, line, ctx: inline_provider(p.stem),
        ),
        FileStore(
            "orchestrator_activity", tasks, ("*/.activity.jsonl",),
            provider=activity_provider,
        ),
        FileStore(
            "orchestrator_logs", tasks, ("*.jsonl", "*.log", "*.txt"),
            ("*/.activity.jsonl", "*/artifacts/*", "*/work/*"),
            provider=task_log_provider,
        ),
        FileStore(
            "job_activity", home / "jobs", ("*.activity.jsonl", "*.log"),
            provider=lambda p, line, ctx: _line_provider(line, ctx),
        ),
        FileStore("telemetry", home / "telemetry", ("*.jsonl", "*.log"), cloud_override=False),
        FileStore("logs", home / "logs", ("*.log", "*.jsonl", "*.txt"), cloud_override=False),
        # Browser console captured for an agent's Playwright session.
        FileStore("playwright_console", home / "orchestrator" / ".playwright-mcp", ("*.log",)),
    ]


def claude_projects_store(root: Path) -> FileStore:
    """Claude CLI's own session files: every text file under the root."""
    return FileStore(
        "claude_projects", root, ("*.jsonl", "*.txt", "*.json"),
        provider=lambda p, line, ctx: "claude-code",
    )


def _line_ts(line: Optional[dict]) -> Optional[str]:
    if not isinstance(line, dict):
        return None
    for k in ("timestamp", "ts", "created_at", "time"):
        if line.get(k):
            return _norm_ts(line[k])
    return None


def _scrub_file(
    fs: FileStore, path: Path, m: Matcher, report: Report, *, apply: bool, min_age_s: float,
    now: float,
) -> None:
    count = report.store(fs.label)
    count.scanned += 1
    try:
        st = path.stat()
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError as exc:
        count.errors.append(f"{path}: {exc.strerror or exc}")
        return
    if b"\0" in raw[:8192]:
        return
    text = raw.decode("utf-8", errors="surrogateescape")
    if not m.hit(text):
        return
    whole_json = path.suffix == ".json"
    if whole_json:
        try:
            json.loads(text)
        except ValueError:
            whole_json = False
    ctx: dict = {}
    lines = text.split("\n")
    out: list[str] = []
    hit_lines = 0
    file_ts = _norm_ts(st.st_mtime)
    for ln in lines:
        parsed: Optional[dict] = None
        head = ln.lstrip()[:1]
        if head == "{":
            try:
                obj = json.loads(ln)
                parsed = obj if isinstance(obj, dict) else None
            except ValueError:
                parsed = None
        provider = fs.provider(path, parsed, ctx)  # also tracks subtask CLIs
        names = m.found(ln)
        if not names:
            out.append(ln)
            continue
        hit_lines += 1
        cloud = fs.cloud_override if fs.cloud_override is not None else is_cloud(provider)
        report.hits.append(
            Hit(fs.label, _group_of(fs, path), names, _line_ts(parsed) or file_ts, cloud)
        )
        out.append(m.scrub_text(ln))
    count.hit_units += hit_lines
    count.files += 1
    count.groups.add(_group_of(fs, path))
    new_text = "\n".join(out)
    if whole_json:
        try:
            json.loads(new_text)
        except ValueError:
            count.errors.append(f"{path}: redaction would break the file's JSON — not touched")
            count.after = (count.after or 0) + hit_lines if apply else count.after
            return
    left = sum(1 for ln in out if m.hit(ln))
    if now - st.st_mtime < min_age_s:
        count.skipped.append(str(path))
        if apply:
            count.after = (count.after or 0) + hit_lines
        return
    if not apply:
        return
    tmp = path.with_name(f".{path.name}.scrub-{os.getpid()}.tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, new_text.encode("utf-8", errors="surrogateescape"))
            os.fchmod(fd, st.st_mode & 0o7777)
            os.fsync(fd)
        finally:
            os.close(fd)
        cur = path.stat()
        if (cur.st_size, cur.st_mtime_ns, cur.st_ino) != (st.st_size, st.st_mtime_ns, st.st_ino):
            os.unlink(tmp)
            count.skipped.append(f"{path} (changed during scrub)")
            count.after = (count.after or 0) + hit_lines
            return
        # Keep the times: Claude's resume list and okuro's trace ingester
        # (agent_sessions.source_mtime) key off them.
        os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
        os.replace(tmp, path)
    except OSError as exc:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        count.errors.append(f"{path}: {exc.strerror or exc}")
        count.after = (count.after or 0) + hit_lines
        return
    count.changed += hit_lines - left
    count.after = (count.after or 0) + left


def _group_of(fs: FileStore, path: Path) -> str:
    if fs.label in ("orchestrator_activity", "orchestrator_logs"):
        try:
            return path.resolve().relative_to(fs.root.resolve()).parts[0]
        except ValueError:
            return path.parent.name
    if fs.label == "claude_projects":
        # A subagent file lives under <project>/<session>/subagents/.
        parts = path.resolve().relative_to(fs.root.resolve()).parts
        return parts[1].removesuffix(".jsonl") if len(parts) > 1 else path.stem
    return path.stem


# ── the cold trace archive ───────────────────────────────────────────


ARCHIVE_LABEL = "trace_archive"


def _scrub_archive(m: Matcher, report: Report, provider_of, *, apply: bool) -> None:
    """The cold trace archive (``sense/distill/archive.py``, zstd JSONL).

    After compaction it holds the ONLY copy of every agent_events body older
    than 30 days, outside ``$OKURO_HOME`` — so neither the DB stores nor the
    residue audit see it. A scrub that skipped it would re-audit to zero while
    the value sits on the archive volume. Every generation file is scanned;
    ``archive.replace_redacted`` is the only rewrite, and it refuses anything
    but a body change.
    """
    from okuro.sense.distill import archive as _archive

    count = report.store(ARCHIVE_LABEL)
    root = _archive.archive_root()
    if root.is_dir():
        for path in sorted(root.glob("*/*.jsonl.zst")):
            if path.is_symlink() or not path.is_file():
                continue
            count.scanned += 1
            try:
                rows = _archive.read_archive(path)
            except _archive.ArchiveError as exc:
                count.errors.append(str(exc))
                continue
            out: list[dict] = []
            hit_rows = 0
            for r in rows:
                names = m.found(r.get("text")) | m.found(r.get("content_json"))
                if not names:
                    out.append(r)
                    continue
                hit_rows += 1
                sid = str(r.get("session_id") or path.name.split(".")[0])
                report.hits.append(
                    Hit(
                        ARCHIVE_LABEL, sid, names, _norm_ts(r.get("timestamp")),
                        is_cloud(provider_of(DB_STORES[0], sid)),
                    )
                )
                count.groups.add(sid)
                out.append(
                    dict(
                        r,
                        text=m.scrub_text(r.get("text")),
                        content_json=m.scrub_text(r.get("content_json")),
                    )
                )
            if not hit_rows:
                continue
            count.hit_units += hit_rows
            count.files += 1
            left = sum(1 for r in out if m.hit(r.get("text")) or m.hit(r.get("content_json")))
            if not apply:
                continue
            try:
                _archive.replace_redacted(path, out)
            except _archive.ArchiveError as exc:
                count.errors.append(str(exc))
                count.after = (count.after or 0) + hit_rows
                continue
            count.changed += hit_rows - left
            count.after = (count.after or 0) + left
    if apply and count.after is None:
        count.after = 0


# ── residue audits (read-only, never rewritten) ──────────────────────

_FTS_SHADOW = re.compile(r".*_(data|idx|docsize|config)$")


def audit_other_tables(db, m: Matcher, report: Report, skip: set[tuple[str, str]]) -> None:
    """Every TEXT value in every other table: counts per table.column."""
    tables = db.fetchall(
        "SELECT name, sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    )
    for t in tables:
        name, sql = t["name"], (t["sql"] or "")
        if sql.upper().startswith("CREATE VIRTUAL") or _FTS_SHADOW.match(name):
            continue
        cols = [c for c in _columns(db, name) if (name, c) not in skip]
        if not cols:
            continue
        sel = ", ".join(f'"{c}"' for c in cols)
        try:
            last = None
            while True:
                if last is None:
                    rows = db.fetchall(
                        f'SELECT rowid AS _rid, {sel} FROM "{name}" ORDER BY rowid LIMIT ?', (_PAGE,)
                    )
                else:
                    rows = db.fetchall(
                        f'SELECT rowid AS _rid, {sel} FROM "{name}" WHERE rowid > ? '
                        "ORDER BY rowid LIMIT ?",
                        (last, _PAGE),
                    )
                if not rows:
                    break
                for r in rows:
                    last = r["_rid"]
                    for c in cols:
                        if m.hit(r[c]):
                            key = f"db:{name}.{c}"
                            report.residue[key] = report.residue.get(key, 0) + 1
        except Exception as exc:  # noqa: BLE001 — WITHOUT ROWID etc.
            report.notes.append(f"residue audit skipped table {name}: {type(exc).__name__}")


def audit_other_files(home: Path, m: Matcher, report: Report, covered: list[FileStore]) -> None:
    """Text files under the okuro home that no file store owns: counts per path."""
    owned = {p.resolve() for fs in covered for p in fs.files()}
    home = home.resolve()
    for dp, dns, fns in os.walk(home, followlinks=False):
        rel_dp = Path(dp).relative_to(home)
        if rel_dp == Path("."):
            dns[:] = [d for d in dns if d not in RESIDUE_SKIP_DIRS]
        if rel_dp.parts[:1] == ("sessions",):
            dns[:] = []  # an isolated CLI home lives in there
        for fn in fns:
            p = Path(dp) / fn
            if p.name.startswith("okuro.db") or p.suffix in (".db", ".db-wal", ".db-shm"):
                continue
            if p.is_symlink() or not p.is_file() or p.resolve() in owned:
                continue
            try:
                if p.stat().st_size > 512 * 1024 * 1024:
                    continue
                with open(p, "rb") as fh:
                    raw = fh.read()
            except OSError:
                continue
            if b"\0" in raw[:8192]:
                continue
            text = raw.decode("utf-8", errors="replace")
            if m.hit(text):
                n = sum(1 for ln in text.split("\n") if m.hit(ln))
                report.residue[f"file:{p.relative_to(home).as_posix()}"] = n


# ── entry point ──────────────────────────────────────────────────────


def _make_provider_of(db, home: Path) -> Callable[[DbStore, str], Optional[str]]:
    cache: dict[tuple[str, str], Optional[str]] = {}
    tasks_root = home / "orchestrator" / "tasks"

    def provider_of(st: DbStore, grp: str) -> Optional[str]:
        key = (st.label, grp)
        if key in cache:
            return cache[key]
        val: Optional[str] = None
        if st.provider_sql:
            try:
                r = db.fetchone(st.provider_sql, (grp,))
                val = r["provider"] if r else None
            except Exception:  # noqa: BLE001
                val = None
        elif st.label == "task_events":
            val = _task_provider(tasks_root / grp)
        cache[key] = val
        return val

    return provider_of


def run(
    *,
    db=None,
    home: Optional[Path] = None,
    claude_root: Optional[Path] = None,
    okuro_stores: bool = True,
    claude_projects: bool = False,
    apply: bool = False,
    min_age_s: float = DEFAULT_MIN_AGE_S,
    residue: bool = True,
    matcher: Optional[Matcher] = None,
    now: Optional[float] = None,
    files: bool = True,
) -> Report:
    """Scan (and with ``apply`` rewrite) the selected stores. Never raises
    for one bad file or row — it is recorded in the report instead."""
    m = matcher or Matcher.current()
    report = Report(applied=apply, secrets=m.size)
    if m.size == 0:
        report.notes.append("no secret values known — keyring locked or empty; nothing scanned")
        return report
    now = time.time() if now is None else now

    if okuro_stores:
        if db is None:
            from okuro.db import get_db

            db = get_db()
        if home is None:
            from okuro.db.engine import okuro_home

            home = okuro_home()
        provider_of = _make_provider_of(db, home)
        for st in DB_STORES:
            rowids = _scan_db_store(db, st, m, report, provider_of)
            if apply:
                _apply_db_store(db, st, m, rowids, report)
        if apply:
            _checkpoint(db, report)

        def inline_provider(sid: str) -> Optional[str]:
            return provider_of(DB_STORES[1], sid)

        # A copied DB (--db) is scrubbed alone: its files are the live ones.
        stores = okuro_file_stores(home, inline_provider) if files else []
        for fs in stores:
            report.store(fs.label)
            for p in fs.files():
                _scrub_file(fs, p, m, report, apply=apply, min_age_s=min_age_s, now=now)
            if apply and report.store(fs.label).after is None:
                report.store(fs.label).after = 0
        # The archive is a file store outside $OKURO_HOME; a copied DB (--db,
        # files=False) is scrubbed alone, like the other file stores.
        if files:
            _scrub_archive(m, report, provider_of, apply=apply)
        if residue:
            skip = {(st.table, c) for st in DB_STORES for c in st.columns}
            audit_other_tables(db, m, report, skip)
            if files:
                audit_other_files(home, m, report, stores)

    if claude_projects:
        root = claude_root or (Path.home() / ".claude" / "projects")
        fs = claude_projects_store(root)
        report.store(fs.label)
        for p in fs.files():
            _scrub_file(fs, p, m, report, apply=apply, min_age_s=min_age_s, now=now)
        if apply and report.store(fs.label).after is None:
            report.store(fs.label).after = 0
    return report


def open_db_copy(path: Path):
    """An okuro.db COPY (e.g. a pre-migration backup in okuro's backup dir) opened
    through okuro's own connection class — same sentinels, same write lock,
    same write seam. Never migrates it. The copy is switched to WAL mode on
    first open, as every okuro connection does."""
    from okuro.db.sqlite import SQLiteDB

    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise FileNotFoundError(f"not a regular file: {path}")
    return SQLiteDB(path)


__all__ = [
    "DB_STORES",
    "DEFAULT_MIN_AGE_S",
    "LOCAL_PROVIDERS",
    "Matcher",
    "Report",
    "claude_projects_store",
    "is_cloud",
    "okuro_file_stores",
    "open_db_copy",
    "run",
]
