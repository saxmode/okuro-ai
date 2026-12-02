# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: ingest_once — take first-sight items through transcribe → library →
#          extract → route. Daemon entry `sources-ingest`.
# index: limits | def library_dir | def _transcribe | def _write_library |
#        GENERIC_SUFFIXES | def subject_key | def repo_key | def _gate | def _route_todo | def _process | def _sync_library | def ingest_once
# AGENT_HEADER_END -->
"""The per-item pipeline for okuro sources.

    new ──download+transcribe──> transcribed ──extract──> done
     │                                │                     (routed_to = todos | none)
     └── 3 failed attempts ──> failed └── bridge down: stays, retried next tick

Knowledge and tasks are separated on purpose:

* KNOWLEDGE — every transcript lands as markdown in the sources library, a
  local-folder corpus, so ``cortex_search(project='default__sources-library')``
  finds what any followed creator ever said. Nothing is gated here.
* TASKS — only an action that passes the gates becomes a todo. The gates are
  the scanner's, kept because each one fixed a measured flood: importance
  ≥ MIN_SCORE, a bare "follow" only at ≥ FOLLOW_MIN_SCORE, one todo per subject.

Transcription runs on okuro's own recogniser (voice.whisper_cpu → on a GPU a
governed broker tenant with idle unload), replacing the scanner's ungoverned
CPU whisper container.
"""

from __future__ import annotations

import logging
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import Callable, Optional

log = logging.getLogger(__name__)

MAX_ITEMS_PER_RUN = 6
#: wall budget per tick — no new item STARTS after it (one long video can take
#: ~10 min of speech recognition; the task timeout is 1500 s)
TICK_BUDGET_S = 900
MAX_ATTEMPTS = 3
MIN_SCORE = 5
FOLLOW_MIN_SCORE = 8
LIBRARY_CORPUS = "sources-library"


def library_dir() -> Path:
    from okuro.db.engine import okuro_home

    return okuro_home() / "sources" / "library"


def _slug(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", s or "unknown").strip("-")[:60] or "unknown"


def _priority(score: int) -> int:
    """Capped at 3 on purpose (memory 9b0f6935): saves never occupy the top
    urgency bands. HIGHER = more urgent in okuro."""
    return 3 if score >= 9 else 2 if score >= 7 else 1


def _transcribe(item: dict) -> str:
    """The platform's captions when it has them; otherwise download the audio
    and run okuro's recogniser. Temp files never outlive the call."""
    from okuro.sources.platforms import download_audio, fetch_captions
    from okuro.voice import whisper_cpu

    tmp = Path(tempfile.mkdtemp(prefix="okuro-sources-"))
    cookiefile = _cookiefile(item)
    try:
        captions = fetch_captions(item["url"], tmp / "cap", cookiefile=cookiefile)
        if captions:
            return captions
        audio = download_audio(item["url"], tmp, cookiefile=cookiefile)
        model = whisper_cpu._get_model()
        segments, _info = model.transcribe(str(audio), beam_size=1, vad_filter=True)
        return " ".join((s.text or "").strip() for s in segments).strip()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        if cookiefile:
            Path(cookiefile).unlink(missing_ok=True)


def _cookiefile(item: dict) -> Optional[str]:
    """A source may name a keyring entry holding a Netscape cookie file body."""
    key = item.get("secret_key")
    if not key:
        return None
    from okuro.sources.collections import cookiefile_from_keyring

    return cookiefile_from_keyring(key)


def _write_library(item: dict, transcript: str) -> Path:
    path = library_dir() / item["platform"] / _slug(item.get("author") or "") / f"{_slug(item['platform_id'])}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    title = (item.get("title") or "").replace("\n", " ").strip()
    path.write_text(
        f"# {title[:120] or item['url']}\n\n"
        f"- platform: {item['platform']}\n- creator: {item.get('author') or 'unknown'}\n"
        f"- url: {item['url']}\n- posted: {item.get('posted_at') or 'unknown'}\n"
        f"- first seen: {item['first_seen_at']}\n- source: {item.get('source_label') or ''}\n\n"
        f"## Caption\n\n{title or '(none)'}\n\n## Transcript\n\n{transcript or '(no speech)'}\n",
        encoding="utf-8")
    return path


#: words that name a FORM of a product, not a different product — stripped
#: from the END of a subject name only ("InfraNodus MCP Server" → "infranodus").
#: Deliberately an explicit list, never fuzzy similarity: title resemblance is
#: not identity (memory c47ce9ee — token Jaccard failed in both directions).
#: Not here on purpose: "code", "studio", "pro", "agent" (Claude ≠ Claude Code),
#: and any number (GPT 4 ≠ GPT 5).
GENERIC_SUFFIXES = frozenset({
    "mcp", "server", "servers", "app", "apps", "api", "apis", "cli", "sdk", "sdks",
    "plugin", "plugins", "extension", "extensions", "integration", "integrations",
    "tool", "tools", "library", "lib", "package", "framework", "platform",
    "beta", "alpha", "preview", "release", "update", "official",
})


def subject_key(name: Optional[str]) -> str:
    """A subject's identity: lowercase alphanumeric tokens, generic suffix words
    peeled off the end, joined without spaces (Cortex.OS = Cortex OS = CortexOS).
    Empty when nothing specific is left ("MCP Server" alone names nothing)."""
    tokens = re.findall(r"[a-z0-9]+", (name or "").lower())
    if tokens and tokens[0] == "the":
        tokens = tokens[1:]
    while tokens and tokens[-1] in GENERIC_SUFFIXES:
        tokens.pop()
    return "".join(tokens)


def repo_key(url: Optional[str]) -> str:
    """owner/repo of a verified code-host URL — one repository is one subject
    whatever the creator calls it. Official URLs are NOT used: a company
    homepage is shared by every product it makes."""
    m = re.match(r"https?://(?:www\.)?(github\.com|gitlab\.com|huggingface\.co)/([^/?#]+)/([^/?#]+)",
                 (url or "").strip(), re.I)
    if not m:
        return ""
    return f"{m.group(1).lower()}/{m.group(2).lower()}/{m.group(3).lower().removesuffix('.git')}"


def _gate(store, item: dict, action: dict) -> Optional[str]:
    """Reason to NOT create a todo, or None to create one."""
    score = action.get("importance_score", 0)
    if score < MIN_SCORE:
        return f"importance {score} < {MIN_SCORE}"
    if action.get("verb") == "follow" and score < FOLLOW_MIN_SCORE:
        return f"follow-only, importance {score} < {FOLLOW_MIN_SCORE}"
    key, repo = subject_key(action.get("tool_name")), repo_key(action.get("repo_url"))
    if key or repo:
        rows = store.db().fetchall(
            "SELECT id, json_extract(extraction, '$.tool_name') AS tool,"
            " json_extract(extraction, '$.repo_url') AS repo FROM source_items"
            " WHERE routed_to='todos' AND id != ?", (item["id"],))
        for r in rows:
            if key and subject_key(r["tool"]) == key:
                return f"subject {key!r} already tracked by item {r['id']}"
            if repo and repo_key(r["repo"]) == repo:
                return f"repository {repo} already tracked by item {r['id']}"
    return None


def _route_todo(item: dict, action: dict) -> str:
    from okuro.sense import todos

    links = [("Official", action.get("official_url")), ("Repo", action.get("repo_url")),
             ("Docs", action.get("docs_url"))] + [("Link", u) for u in action.get("links") or []]
    lines = [action.get("what_it_is") or "", "", f"**Why:** {action.get('brief') or ''}", ""]
    lines += [f"- {k}: {u}" for k, u in links if u]
    lines += [f"- Source: {item['url']} (@{item.get('author') or 'unknown'})"]
    if action.get("research_query"):
        lines += ["", f"**Research next:** {action['research_query']}"]
    todo = todos.todo_add(
        title=action["title"][:120],
        detail="\n".join(lines).strip(),
        priority=_priority(action["importance_score"]),
        project=item.get("project"),
        source="ingress",
        # 'sources:' is a curated inbox prefix → kind 'saved' (inbox/reducer.py).
        source_event_id=f"sources:{item['platform']}:{item['platform_id']}",
        context={"scanner": "sources", "bucket": "saved", "source_kind": "source_item",
                 "source_id": item["source_id"], "project": item.get("project"),
                 "topic": action.get("topic"), "entities": [action["tool_name"]] if action.get("tool_name") else [],
                 "verb": action["verb"], "importance": action["importance_score"],
                 "confidence": action["confidence"], "url": item["url"],
                 "rationale": action.get("brief")},
    )
    return todo["id"]


def _fail(store, item: dict, error: str, keep_stage: str) -> None:
    attempts = int(item.get("attempts") or 0) + 1
    store.set_item(item["id"], attempts=attempts, error=error[:500],
                   stage="failed" if attempts >= MAX_ATTEMPTS else keep_stage)


def _process(store, item: dict, *, transcribe: Callable, extract: Callable) -> str:
    from okuro.sources.extractor import ExtractDeferred, ExtractUnavailable

    if item["stage"] == "new":
        try:
            transcript = transcribe(item)
        except Exception as exc:  # noqa: BLE001 — download/ASR: count an attempt
            _fail(store, item, f"transcribe: {type(exc).__name__}: {exc}", "new")
            return "error"
        if not transcript and not (item.get("title") or "").strip():
            store.set_item(item["id"], stage="skipped", error="no speech and no caption")
            return "skipped"
        path = _write_library(item, transcript)
        store.set_item(item["id"], stage="transcribed", transcript_path=str(path), error=None)
        item = {**item, "stage": "transcribed", "transcript_path": str(path)}

    transcript = Path(item["transcript_path"]).read_text(encoding="utf-8") if item.get("transcript_path") else ""
    try:
        action = extract(platform=item["platform"], author=item.get("author"),
                         title=item.get("title"), transcript=transcript)
    except ExtractDeferred:
        # The spend bound of this run, not the item and not the bridge: it
        # waits in 'transcribed' for the next run, with no error written.
        return "spend_deferred"
    except ExtractUnavailable as exc:
        # The bridge is down, not the item bad: no attempt is burned, the item
        # waits in 'transcribed' (its transcript is already searchable).
        store.set_item(item["id"], error=f"extract: {exc}"[:500])
        return "bridge_down"
    if action is None:
        # An unusable reply is a failed attempt, not a verdict: before
        # 2026-10-05 the item went to 'done' (routed_to none) and was never
        # looked at again. Retried up to MAX_ATTEMPTS like any other failure.
        _fail(store, item, "extractor reply unusable", "transcribed")
        return "error"

    reason = _gate(store, item, action)
    if reason:
        store.set_item(item["id"], stage="done", extraction=action, routed_to="none", error=reason)
        return "done"
    todo_id = _route_todo(item, action)
    store.set_item(item["id"], stage="done", extraction=action, routed_to="todos", target_id=todo_id, error=None)
    return "routed"


def _sync_library() -> None:
    """Keep the transcript library searchable — register it once, then sync."""
    try:
        from okuro.corpus import lifecycle

        slug = f"default__{LIBRARY_CORPUS}"
        if lifecycle.get_corpus(slug):
            lifecycle.sync_corpus(slug)
        else:
            library_dir().mkdir(parents=True, exist_ok=True)
            lifecycle.add_corpus(source_type="local_folder", config={"path": str(library_dir())},
                                 name=LIBRARY_CORPUS)
    except Exception:  # noqa: BLE001 — searchability lag is not an ingest failure
        log.exception("sources: library corpus sync failed")


def ingest_once(max_items: int = MAX_ITEMS_PER_RUN, *, store=None, transcribe=None,
                extract=None, sync=None, budget_s: float = TICK_BUDGET_S) -> dict:
    """Daemon handler for ``sources-ingest``.

    One bad item never stops the tick; the tick ENDS through
    ``okuro.system.job_status.finish``: items that failed (or a bridge that
    went down) make it partial, nothing processed makes it a skip — never
    "ok". Nothing picked is a quiet noop.
    """
    from okuro.system.job_status import finish

    from okuro.sources.extractor import extract as _extract
    from okuro.sources.store import get_store

    store = store or get_store()
    items = store.items(stage=("transcribed", "new"), limit=max_items)
    out = {"picked": len(items), "routed": 0, "done": 0, "skipped": 0, "error": 0}
    started = time.monotonic()
    for n, item in enumerate(items):
        if n and time.monotonic() - started > budget_s:
            out["deferred"] = len(items) - n   # picked up by the next tick
            break
        try:
            res = _process(store, item, transcribe=transcribe or _transcribe, extract=extract or _extract)
        except Exception as exc:  # noqa: BLE001 — one bad item never stops the tick
            log.exception("sources-ingest: item %s", item["id"])
            _fail(store, item, f"{type(exc).__name__}: {exc}", item["stage"])
            res = "error"
        if res == "spend_deferred":
            out["deferred"] = len(items) - n   # every later call is refused too
            break
        out[res] = out.get(res, 0) + 1
        if res == "bridge_down":
            break   # do not hammer a dead bridge with the rest of the batch
    if out["picked"] and out["picked"] != out["error"]:
        (sync or _sync_library)()
    out["backlog"] = store.stage_counts()
    log.info("sources-ingest: %s", out)
    failed = out["error"] + out.get("bridge_down", 0)
    why = ("extraction bridge down — the rest of the batch waits"
           if out.get("bridge_down") else "see the items' error column")
    finish(out["routed"] + out["done"] + out["skipped"], failed, "source items", why=why,
           deferred=out.get("deferred", 0))
    return out


__all__ = ["ingest_once", "library_dir", "MAX_ITEMS_PER_RUN", "MIN_SCORE", "FOLLOW_MIN_SCORE"]
