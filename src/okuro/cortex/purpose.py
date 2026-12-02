# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: One rule for a file's purpose — derived from what the file says about itself, an LLM line only when it says nothing
# index:
#   imports
#   ENRICHMENT_LOG
#   FAILURES_LOG
#   FAILURE_RETRY_BUDGET
#   FAILURE_RETRY_WINDOW_DAYS
#   BATCH_SIZE
#   MAX_PER_CYCLE
#   ENRICH_BUDGET_S
#   WEAK_PURPOSE_PATTERNS
#   def is_weak_purpose
#   def derive_purpose
#   def structure_changed
#   def _build_prompt
#   def _parse_response
#   def _log_enrichment
#   def log_failure
#   def recent_failure_count
#   def generate_purposes
#   def enrich_sidecar
#   def churn_alerts
# AGENT_HEADER_END -->
"""
A file's one-line purpose: derived first, generated only when nothing is there.

ONE derivation rule (:func:`derive_purpose`) serves the scanner, the enricher
and the vector index. Until 2026-10-05 there were two: the scanner wrote
"<stem> module" whenever its parser found no docstring, while the indexer's own
fallback read the markdown H1 / YAML description — but never ran, because the
scanner's weak sidecar entry got there first. The enricher then paid a model
call per file to describe what its title already said (3,955 calls for the
sources library on 2026-10-04/05).

An LLM line is generated only for a file that says nothing usable about itself,
and is NOT regenerated because the bytes changed: a purpose changes when the
file's structure does (:func:`structure_changed`), not on every edit. Measured
before that rule: 4,163 of 4,202 repeat calls since 2026-07-27 were triggered by
an edit resetting the purpose, each returning a paraphrase of the last one
(orchestrator/engine.py: 33 calls, 33 wordings of one meaning).

Model choice is the bridge's, by capability + tier: ``fast-draft`` runs on its
routing entry (claude/haiku) and falls back to the local gateway's fast tier
when that CLI is unavailable or its call fails (bridge config
``fallback_local``).
"""

import json
import logging
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from . import sidecar as sidecar_mod
from .sidecar import SidecarEntry
from okuro.db.engine import okuro_home

log = logging.getLogger(__name__)

ENRICHMENT_LOG = okuro_home() / "cortex" / "enrichment.jsonl"
FAILURES_LOG = okuro_home() / "cortex" / "failures.jsonl"
FAILURE_RETRY_BUDGET = 3
FAILURE_RETRY_WINDOW_DAYS = 7
BATCH_SIZE = 10
MAX_PER_CYCLE = 1000
# Wall-clock budget for the LLM calls of ONE cortex tick, across every
# directory and root. MAX_PER_CYCLE caps a single directory, so it never bounded
# a tick: on 2026-10-04 ~3,000 new source-library transcripts at ~11.4 s per
# serial fast-draft call held one tick for 10.5 h and every tick after it
# skipped. With the budget a backlog drains over many ticks instead, and the
# index step of every root still runs each tick.
ENRICH_BUDGET_S = 120.0

# Purposes that indicate the parser couldn't extract a meaningful description
WEAK_PURPOSE_PATTERNS = re.compile(
    r"^("
    r"\w+ module"          # "utils module", "config module"
    r"|module$"            # just "module"
    r"|\w+ \w+ \w+$"      # 3-word path fragments like "okuro cortex scanner"
    r")$",
    re.IGNORECASE,
)


def is_weak_purpose(purpose: str) -> bool:
    """Check if a purpose string is too generic to be useful."""
    if not purpose or len(purpose) < 5:
        return True
    if WEAK_PURPOSE_PATTERNS.match(purpose.strip()):
        return True
    return False


# Lines a file's head carries that say nothing about what the file is for.
_BOILERPLATE = re.compile(
    r"copyright|licen[cs]e|spdx|generated|auto-generated|do not edit|eslint|prettier"
    r"|@ts-|jshint|^global\s|^use (client|server|strict)$|^#!|agent_header",
    re.IGNORECASE,
)
_PY_DOCSTRING = re.compile(r'^(?:#[^\n]*\n|\s*\n)*\s*[rubfRUBF]{0,2}(?:\'\'\'|""")(.*?)(?:\'\'\'|""")', re.DOTALL)
_MD_FRONTMATTER = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)
_MD_H1 = re.compile(r"^#\s+(.+?)\s*#*\s*$", re.MULTILINE)
_YAML_DESCRIPTION = re.compile(r"^(?:description|summary|purpose):\s*['\"]?(.+?)['\"]?\s*$", re.MULTILINE)
_YAML_TITLE = re.compile(r"^title:\s*['\"]?(.+?)['\"]?\s*$", re.MULTILINE)
_HTML_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_LEADING_BLOCK_COMMENT = re.compile(r"^\s*/\*+(.*?)\*/", re.DOTALL)
_SLASH_COMMENT_EXTS = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".go", ".rs",
                       ".java", ".c", ".h", ".cc", ".cpp", ".hpp", ".cs", ".kt",
                       ".swift", ".css", ".scss"}


def _clean(text: str) -> str:
    """One line: markup, decoration and surrounding quotes stripped."""
    import html

    text = html.unescape(text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"[*_`]+", "", text)
    text = re.sub(r"^[\s=\-#*/>:|~]+|[\s=\-#*/>:|~]+$", "", text)
    return " ".join(text.split()).strip("\"'")


def _usable(text: Optional[str]) -> bool:
    """A derived line is a purpose only if it would also pass as an LLM one,
    says at least a few words, and is not licence/tooling boilerplate."""
    if not text or is_weak_purpose(text):
        return False
    if len(text.split()) < 3:
        return False
    return not _BOILERPLATE.search(text)


def _leading_comment(content: str) -> Optional[str]:
    """First prose line of a file's leading comment block (/* */ or //)."""
    m = _LEADING_BLOCK_COMMENT.match(content)
    if m:
        lines = [_clean(l) for l in m.group(1).splitlines()]
    else:
        lines = []
        for raw in content.splitlines():
            s = raw.strip()
            if not s:
                if lines:
                    break
                continue
            if not s.startswith("//"):
                break
            lines.append(_clean(s.lstrip("/")))
    for line in lines:
        if line and not line.startswith("@") and not _BOILERPLATE.search(line):
            return line
    return None


def derive_purpose(
    file_path: Path,
    content: str,
    parsed_purpose: Optional[str] = None,
    declared: Optional[str] = None,
) -> Optional[str]:
    """The purpose a file states about itself, or None when it states none.

    The ONE derivation rule, shared by the scanner (what it writes into the
    sidecar), the enricher (which asks this before paying for a model call)
    and the vector index (its fallback for a file with no sidecar entry).
    Sources, in order: the purpose an inline AGENT_HEADER declares
    (``declared``), the parser's own purpose (python docstring, role.md
    **Purpose:**), the python module docstring, markdown frontmatter
    description/title and the H1, a YAML description, an HTML <title>, the
    leading comment of a C-family file. A candidate that is weak by
    :func:`is_weak_purpose`, shorter than three words, or boilerplate is
    skipped; the result is at most 100 characters, like a generated one.
    """
    suffix = file_path.suffix.lower()
    head = content[:20000]
    candidates: list[Optional[str]] = [declared, parsed_purpose]

    if suffix == ".py":
        m = _PY_DOCSTRING.match(head)
        if m:
            candidates.append(m.group(1).strip().split("\n")[0])
    elif suffix in (".md", ".markdown", ".mdx"):
        fm = _MD_FRONTMATTER.match(head)
        body = head
        if fm:
            for rx in (_YAML_DESCRIPTION, _YAML_TITLE):
                m = rx.search(fm.group(1))
                if m:
                    candidates.append(m.group(1))
            body = head[fm.end():]
        m = _MD_H1.search(body)
        if m:
            candidates.append(m.group(1))
    elif suffix in (".yaml", ".yml"):
        m = _YAML_DESCRIPTION.search(head)
        if m:
            candidates.append(m.group(1))
    elif suffix in (".html", ".htm"):
        m = _HTML_TITLE.search(head)
        if m:
            candidates.append(m.group(1))
    elif suffix in _SLASH_COMMENT_EXTS:
        candidates.append(_leading_comment(head))

    for cand in candidates:
        if not cand:
            continue
        text = _clean(cand)
        if _usable(text):
            return text[:100]
    return None


# A purpose describes what a file is FOR. That changes when its structure does
# (what it defines, its sections), not when a line inside a function does. An
# existing good purpose is regenerated only when fewer than this share of its
# symbols survive (Jaccard over the sidecar's index list).
STRUCTURE_JACCARD_FLOOR = 0.5


def structure_changed(old_index: list[str], new_index: list[str]) -> bool:
    """Has the file's structure changed enough that its purpose may be stale?

    Compares the symbol/section lists the scanner records per file. Adding one
    function to a module of ten is an edit; replacing most of what it defines
    is a different file. A file the parser cannot structure (index
    ``["content"]``) never trips this — its purpose stays until the file is
    renamed or its stated purpose (H1, docstring, title) changes, which
    :func:`derive_purpose` picks up for free.
    """
    a, b = set(old_index or []), set(new_index or [])
    if a == b:
        return False
    if not a or not b:
        return True
    return len(a & b) / len(a | b) < STRUCTURE_JACCARD_FLOOR


def _build_prompt(file_path: Path, content: str, symbols: list[str]) -> str:
    """Build a purpose generation prompt for a single file."""
    # Detect language from extension
    ext_to_lang = {
        ".py": "Python", ".js": "JavaScript", ".ts": "TypeScript",
        ".jsx": "React JSX", ".tsx": "React TSX", ".go": "Go",
        ".rs": "Rust", ".java": "Java", ".sh": "Shell",
        ".yaml": "YAML", ".yml": "YAML", ".toml": "TOML",
        ".md": "Markdown", ".sql": "SQL", ".css": "CSS",
    }
    language = ext_to_lang.get(file_path.suffix.lower(), file_path.suffix)

    lines = content.split("\n")[:50]
    first_50 = "\n".join(lines)

    symbols_str = ", ".join(symbols[:15]) if symbols else "none"

    return (
        "Given this source file, write a one-line purpose description (under 100 chars).\n"
        "Focus on WHAT it does and WHY, not HOW.\n"
        "\n"
        f"File: {file_path.name}\n"
        f"Language: {language}\n"
        f"Key symbols: {symbols_str}\n"
        f"First 50 lines:\n{first_50}\n"
        "\n"
        "Purpose:"
    )


def _parse_response(output: str) -> Optional[str]:
    """Extract clean purpose from LLM response."""
    if not output:
        return None
    # Take first non-empty line, strip quotes and whitespace
    for line in output.strip().split("\n"):
        line = line.strip().strip('"').strip("'").strip()
        if line and len(line) > 5:
            # Truncate to 100 chars
            return line[:100]
    return None


def _log_enrichment(
    file_path: Path,
    old_purpose: str,
    new_purpose: str,
    provider: str,
    model: str,
    duration: float,
) -> None:
    """Append enrichment record for the web dashboard."""
    ENRICHMENT_LOG.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "file": str(file_path),
        "old_purpose": old_purpose,
        "new_purpose": new_purpose,
        "provider": provider,
        "model": model,
        "duration_s": round(duration, 2),
    }
    try:
        with open(ENRICHMENT_LOG, "a") as f:
            f.write(json.dumps(record) + "\n")
    except OSError:
        pass  # Non-critical — don't break enrichment over logging


def log_failure(file_path: Path, stage: str, error: str) -> None:
    """Append one failure record for a file.

    ``stage`` is a coarse bucket: ``bridge``, ``parse``, ``weak``,
    ``read``, ``write``. Used by :func:`recent_failure_count` to apply a
    retry budget — files that exceed it get skipped for a week so we
    don't burn LLM cycles on the same broken file every cron tick.
    """
    FAILURES_LOG.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "file": str(file_path),
        "stage": stage,
        "error": str(error)[:200],
    }
    try:
        with open(FAILURES_LOG, "a") as f:
            f.write(json.dumps(record) + "\n")
    except OSError:
        pass


def recent_failure_count(
    file_path: Path,
    *,
    window_days: int = FAILURE_RETRY_WINDOW_DAYS,
) -> int:
    """Return number of failures recorded for ``file_path`` in the last N days.

    Reads ``FAILURES_LOG`` tail (~200 KB) to keep this O(recent), not O(all
    time). Used by the enrichment loop to apply ``FAILURE_RETRY_BUDGET``.
    """
    if not FAILURES_LOG.is_file():
        return 0
    target = str(file_path)
    cutoff_dt = datetime.now(timezone.utc).timestamp() - window_days * 86400
    count = 0
    try:
        size = FAILURES_LOG.stat().st_size
        with open(FAILURES_LOG, "rb") as f:
            if size > 200_000:
                f.seek(size - 200_000)
                f.readline()
            for raw in f:
                try:
                    rec = json.loads(raw)
                except (ValueError, json.JSONDecodeError):
                    continue
                if rec.get("file") != target:
                    continue
                ts = rec.get("timestamp", "")
                try:
                    rec_dt = datetime.strptime(
                        ts.replace("Z", "+0000"), "%Y-%m-%dT%H:%M:%S%z"
                    ).timestamp()
                except ValueError:
                    continue
                if rec_dt >= cutoff_dt:
                    count += 1
    except OSError:
        return 0
    return count


def generate_purposes(
    files: list[tuple[Path, str, list[str], str]],
    max_files: int = MAX_PER_CYCLE,
    deadline: Optional[float] = None,
) -> list[dict]:
    """Generate LLM purposes for a batch of files.

    Args:
        files: list of (file_path, content, symbols, old_purpose) tuples
        max_files: cap per cycle
        deadline: time.monotonic() value after which no further call starts;
            the files not reached are simply left for the next tick

    Returns:
        list of {file_path, purpose, provider, model, success} dicts
    """
    from okuro.bridge.invoke import invoke

    results = []
    batch = files[:max_files]

    for file_path, content, symbols, old_purpose in batch:
        if deadline is not None and time.monotonic() >= deadline:
            break
        prompt = _build_prompt(file_path, content, symbols)

        try:
            response = invoke(prompt, capability="fast-draft", timeout=30)
        except Exception as e:
            log.warning("bridge invoke failed for %s: %s", file_path.name, e)
            log_failure(file_path, "bridge", str(e))
            results.append({
                "file_path": file_path,
                "purpose": None,
                "provider": "error",
                "model": "",
                "success": False,
            })
            # A provider that failed (quota, auth, timeout) is not asked again
            # this tick: the remaining files wait for the next one.
            break

        if response.get("budget_refused"):
            # The bridge's spend guard refused: not this file's failure.
            log.info("purpose enrichment stops this tick: %s", response.get("error"))
            break

        if not response.get("success"):
            log.debug(
                "purpose generation failed for %s: %s",
                file_path.name,
                response.get("error", "unknown"),
            )
            log_failure(
                file_path,
                "bridge",
                response.get("error", "no_success"),
            )
            results.append({
                "file_path": file_path,
                "purpose": None,
                "provider": response.get("provider", "unknown"),
                "model": response.get("model", ""),
                "success": False,
            })
            break  # see above: a failing provider is not asked again this tick

        purpose = _parse_response(response["output"])
        if not purpose or is_weak_purpose(purpose):
            log.debug("LLM returned weak purpose for %s, skipping", file_path.name)
            log_failure(file_path, "weak", purpose or "empty")
            results.append({
                "file_path": file_path,
                "purpose": None,
                "provider": response.get("provider", ""),
                "model": response.get("model", ""),
                "success": False,
            })
            continue

        provider = response.get("provider", "unknown")
        model = response.get("model", "unknown")

        _log_enrichment(
            file_path, old_purpose, purpose, provider, model,
            response.get("duration", 0.0),
        )

        results.append({
            "file_path": file_path,
            "purpose": purpose,
            "provider": provider,
            "model": model,
            "success": True,
        })

    return results


def enrich_sidecar(
    directory: Path,
    root: Optional[Path] = None,
    deadline: Optional[float] = None,
) -> dict:
    """Enrich weak-purpose entries in a directory's sidecar.

    Scans the sidecar for entries with weak purposes, generates better ones
    via LLM, and updates the sidecar in place. With ``deadline`` (a
    time.monotonic() value) it stops starting calls once it passes and saves
    what it has, so a large directory makes progress across ticks.

    A weak entry whose file states its own purpose (:func:`derive_purpose`)
    takes that line with no model call (counted as ``derived``).

    Returns:
        {enriched: int, derived: int, skipped: int, failed: int, no_bridge: bool}
    """
    entries = sidecar_mod.load(directory)
    if not entries:
        return {"enriched": 0, "skipped": 0, "failed": 0, "no_bridge": False}

    # Collect files needing enrichment, skipping any that have exceeded the
    # retry budget — keeps the LLM from chewing on the same broken file
    # every cron tick. Budget resets after FAILURE_RETRY_WINDOW_DAYS.
    to_enrich: list[tuple[Path, str, list[str], str]] = []
    over_budget = 0
    derived = 0
    for filename, entry in entries.items():
        if not is_weak_purpose(entry.purpose):
            continue
        file_path = directory / filename
        if not file_path.exists():
            continue
        try:
            content = file_path.read_text()
        except (OSError, UnicodeDecodeError) as e:
            log_failure(file_path, "read", str(e))
            continue
        # What the file says about itself first — free, and the author's own
        # words. Covers sidecars written before the scanner derived purposes.
        stated = derive_purpose(file_path, content)
        if stated:
            entry.purpose = stated
            entry.generated_by = "derived"
            derived += 1
            continue
        if recent_failure_count(file_path) >= FAILURE_RETRY_BUDGET:
            over_budget += 1
            continue
        to_enrich.append((file_path, content, entry.index, entry.purpose))

    if derived:
        try:
            sidecar_mod.save(directory, entries)
        except OSError as e:
            log_failure(directory, "write", str(e))
            derived = 0

    if not to_enrich:
        return {"enriched": 0, "derived": derived, "skipped": len(entries),
                "failed": 0, "no_bridge": False, "over_budget": over_budget}

    # Check bridge availability before batch
    try:
        from okuro.bridge.providers import resolve_provider
        resolve_provider("fast-draft", None, None)
    except Exception:
        log.info(
            "No LLM providers available — cortex search quality improves "
            "with an LLM configured. Skipping purpose enrichment."
        )
        return {
            "enriched": 0,
            "derived": derived,
            "skipped": len(to_enrich),
            "failed": 0,
            "no_bridge": True,
        }

    results = generate_purposes(to_enrich, deadline=deadline)

    enriched = 0
    failed = 0
    for result in results:
        if result["success"] and result["purpose"]:
            filename = result["file_path"].name
            if filename in entries:
                entries[filename].purpose = result["purpose"]
                entries[filename].generated_by = (
                    f"bridge/{result['model']}"
                )
                enriched += 1
        else:
            failed += 1

    if enriched > 0:
        sidecar_mod.save(directory, entries)
        log.info(
            "enriched %d/%d purposes in %s",
            enriched, len(to_enrich), directory,
        )

    return {
        "enriched": enriched,
        "derived": derived,
        "skipped": len(entries) - len(to_enrich),
        "failed": failed,
        "over_budget": over_budget,
        "no_bridge": False,
        # Weak entries the deadline (or the per-cycle cap) left unattempted —
        # the stat index keeps this sidecar pending until they are reached.
        "remaining": max(0, len(to_enrich) - len(results)),
    }


# ---------------------------------------------------------------------------
# Convergence guard — surfaced on the health bar, not only in the journal
# ---------------------------------------------------------------------------

# More model calls than this for ONE file inside the window means the purpose
# is being reset between ticks again — the July clobber loop (126 calls a day
# for one file) and the edit-triggered paraphrasing (deck_template2.html: 181
# calls, 101 of them under ten minutes apart) both sit far above it. Under the
# structure rule a file earns a second call only by being largely rewritten.
CHURN_CALLS_PER_FILE = 3
CHURN_WINDOW_S = 24 * 3600
_CHURN_TAIL_BYTES = 4_000_000


def _recent_enrichments(window_s: float, now: Optional[float] = None) -> list[dict]:
    """Rows of ENRICHMENT_LOG inside the window, read from the file's tail."""
    if not ENRICHMENT_LOG.is_file():
        return []
    now = time.time() if now is None else now
    cutoff = now - window_s
    rows: list[dict] = []
    with open(ENRICHMENT_LOG, "rb") as f:
        size = ENRICHMENT_LOG.stat().st_size
        if size > _CHURN_TAIL_BYTES:
            f.seek(size - _CHURN_TAIL_BYTES)
            f.readline()
        for raw in f:
            try:
                rec = json.loads(raw)
                ts = datetime.strptime(rec["timestamp"], "%Y-%m-%dT%H:%M:%SZ")
            except (ValueError, KeyError, TypeError):
                continue
            if ts.replace(tzinfo=timezone.utc).timestamp() >= cutoff:
                rows.append(rec)
    return rows


def churn_alerts(now: Optional[float] = None) -> list:
    """Health causes: files whose purpose was generated too often.

    One cause for all of them (they share one mechanism), listing the worst.
    Healthy is []: a converging enricher calls a model about each file once.
    """
    from collections import Counter

    from okuro.system.health_alerts import Alert

    rows = _recent_enrichments(CHURN_WINDOW_S, now)
    per_file = Counter(r.get("file", "") for r in rows)
    churning = [(f, n) for f, n in per_file.most_common() if n > CHURN_CALLS_PER_FILE]
    if not churning:
        return []
    calls = sum(n for _, n in churning)
    return [Alert(
        key="cortex-purpose-churn",
        severity="warning",
        title=f"cortex re-generated the purpose of {len(churning)} file(s) "
              f"more than {CHURN_CALLS_PER_FILE}× in 24 h",
        fix="Something resets these purposes between cortex ticks — compare old_purpose "
            "in ~/.okuro/cortex/enrichment.jsonl with the file's sidecar "
            "(.okuro-index.yaml) and its edits",
        detail=f"{calls} model calls for {len(churning)} file(s) in 24 h",
        count=len(churning),
        items=[f"{n}× {f}" for f, n in churning[:10]],
    )]
