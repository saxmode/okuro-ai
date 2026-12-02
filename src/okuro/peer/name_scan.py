# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: New person names okuro saw in its own memory — the NIGHTLY SCAN
#   (plan 42004a51 §4, critique 23f1947c B2/m4/m5/m7, guard review e6f692e9
#   m3): the memories written since the last run, in the projects the owner
#   ticked, read by the LOCAL model only (bridge.local_only.LOCAL_ONLY), names
#   kept through the deterministic post-filter; and the two daemon entries.
# index: constants | the prompt contract | window (watermark) | gates |
#   prefilter | the model call | run_scan | scan_task | digest_task
# AGENT_HEADER_END -->
"""The nightly name scan (daemon task ``people-name-scan``).

ORDER, per memory (plan §4):
  1. WINDOW   ``(created_at, id)`` after the watermark, and older than
              ``SETTLE_S`` (a row committed late in the watermark's second
              is not skipped: the ids read in that second are kept —
              critique m4). No backfill: the watermark starts at the launch.
              Ids and metadata only: no memory's text is read here.
  2. ACTIVE   confidence > 0.1 and not superseded.
  3. PROJECT  the ALLOWLIST: a project the owner ticked. An unticked one and
              a memory with no project are never read (critique B2) — their
              text is never even fetched: a memory's content is read by id
              only past this gate (review fe879606 m2).
  4. SCREEN   private_screen.KEYWORD_SCREEN (salary, medical, …) → not read.
  5. PREFILTER no capitalised word left after okuro's words, known names and
              common sentence starters → no model call.
  6. MODEL    ``invoke_structured(capability=LOCAL_ONLY)`` inside
              ``in_background()`` + ``asking_for(PURPOSE)``: okuro's own
              gateway on this computer at background priority, or refused.
              The prompt holds the memory text only — no name of okuro's,
              no project, no owner.
  7. FILTER   name_candidates.screen (substring, shape, citation, stoplist,
              owner, known, blocked).
  8. RECORD   name_candidates.record; the watermark moves on per memory.

STOPPING. A REFUSAL (gpu_busy, gateway_down, …) stops the night's run and
keeps the watermark: it is never retried, the next night resumes there. A
plain failure of the call (no refusal code) stops the run too; after
``STUCK_LIMIT`` runs failing on the SAME memory that memory is passed and
counted, so one bad memory cannot stall every night. An unusable reply (no
JSON, wrong schema, empty) is counted and passed at once (critique m4).

NOTHING NAMES A NAME outside the candidate rows: the state, the outcome, the
log lines and every raised message carry counts and codes only (critique
m5); an unexpected error is re-raised as its class name.
"""

from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

from okuro.peer import name_candidates as NC
from okuro.peer.private_screen import is_private_context

log = logging.getLogger("okuro.peer.name_scan")

#: memories read per run at most, and the run's own time budget (the task's
#: timeout is 3600 s): small batches, the rest the next night.
MAX_PER_RUN = 200
BUDGET_S = 2700
#: a memory is read once it is this old (a write still committing in the
#: watermark's second is not skipped)
SETTLE_S = 120
#: the text one model call reads at most; chunks overlap so a name on a
#: boundary is whole in one of them
CHUNK_CHARS = 6000
CHUNK_OVERLAP = 100
STUCK_LIMIT = 3
CALL_TIMEOUT_S = 330          # a cold first call loads the model (extract_v2 measured 289 s)
#: what okuro's gateway is told this call is for (bridge.local.asking_for)
PURPOSE = "people: names in memory"

SYSTEM_PROMPT = (
    "List the names of real, individual people mentioned in the text. Copy each name exactly "
    "as written. Exclude companies, products, software, AI models, places, projects, example "
    "characters, and authors cited as references. Return JSON only; an empty list if none."
)
SCHEMA: dict[str, Any] = {
    "type": "object", "required": ["names"], "additionalProperties": False,
    "properties": {"names": {"type": "array", "maxItems": 20,
                             "items": {"type": "string", "maxLength": 60}}},
}

# --- outcomes (state.last_outcome; the daemon reason) -------------------------------
OK, NOTHING, NOT_CONFIRMED, NO_KEY, REFUSED, FAILED, MORE_LEFT = (
    "ok", "nothing_new", "projects_not_ticked", "key_unavailable", "refused", "call_failed",
    "more_left")

#: Capitalised words that start sentences and headings; never asked about alone.
_COMMON = frozenset("""
the this that these those a an and or but if when then so it its we i you he she they in on at
of for to from with by as is are was were be not no yes do don't never always use run see note
fix why how what which who where after before each every all any some one two three new old
measured inferred owner user agent step item todo test tests file files root class sites done
open closed next last first also only both via per under over into out up down here there now
today monday tuesday wednesday thursday friday saturday sunday january february march april may
june july august september october november december jan feb mar apr jun jul aug sep sept oct
nov dec der die das ein eine und oder nicht ist im am mit für von zu bei nach auf aus
fixed added removed changed kept why rule rules decision gotcha learning convention architecture
""".split())
_CAP_WORD = re.compile(r"(?<![\w\-])([^\W\d_][\w'’\-]+)")


def _chunks(text: str) -> list[str]:
    text = text or ""
    if len(text) <= CHUNK_CHARS:
        return [text]
    step = CHUNK_CHARS - CHUNK_OVERLAP
    return [text[i:i + CHUNK_CHARS] for i in range(0, len(text) - CHUNK_OVERLAP, step)]


def worth_asking(text: str, idx: NC.Index) -> bool:
    """True when a capitalised word is left that could be a name (the
    prefilter: an optimisation, never a filter of what is kept)."""
    for m in _CAP_WORD.finditer(text or ""):
        word = m.group(1)
        if not word[0].isupper():
            continue
        norm = NC.normalise(word)
        if not norm or norm in _COMMON or norm in idx.stop_tokens or norm in idx.tokens:
            continue
        if word.isupper() and len(word) > 1:         # an acronym
            continue
        return True
    return False


# --- the model call --------------------------------------------------------------------

def _ask(chunk: str) -> tuple[str, Any]:
    """``("ok", [names])`` · ``("refused", code)`` · ``("failed", "")`` ·
    ``("unusable", failure kind)``. The memory text goes to okuro's local
    gateway or nowhere."""
    from okuro.bridge.local import asking_for, in_background
    from okuro.bridge.local_only import LOCAL_ONLY
    from okuro.bridge.structured import REFUSED as S_REFUSED, TRANSPORT, invoke_structured

    with in_background(), asking_for(PURPOSE):
        res = invoke_structured(chunk, SCHEMA, capability=LOCAL_ONLY, system_prompt=SYSTEM_PROMPT,
                                temperature=0.0, timeout=CALL_TIMEOUT_S, transport_retries=0)
    if res.ok:
        names = (res.data or {}).get("names") if isinstance(res.data, dict) else None
        return "ok", [n for n in (names or []) if isinstance(n, str)]
    if res.failure == S_REFUSED:
        return "refused", res.refused or "refused"
    if res.failure == TRANSPORT:
        return "failed", ""
    return "unusable", res.failure or "unusable"


# --- the run ---------------------------------------------------------------------------

def _window(db, state: dict, cutoff: str, limit: int) -> list[dict]:
    """The memories after the watermark — ids and metadata, never the text."""
    seen = [i for i in state["watermark_ids"] if isinstance(i, str)]
    marks = ", ".join("?" for _ in seen) or "''"
    return db.fetchall(
        "SELECT id, project, confidence, supersedes, session_id, source_agent, "
        "created_at FROM agent_memory "
        f"WHERE (created_at > ? OR (created_at = ? AND id NOT IN ({marks}))) AND created_at < ? "
        "ORDER BY created_at, id LIMIT ?",
        (state["watermark_at"], state["watermark_at"], *seen, cutoff, limit))


def _content(db, memory_id: str) -> str:
    """The text of ONE memory, read only once its project passed the allowlist."""
    row = db.fetchone("SELECT content FROM agent_memory WHERE id = ?", (memory_id,))
    return (row["content"] if row else "") or ""


def _advance(state: dict, row: dict) -> None:
    if row["created_at"] > state["watermark_at"]:
        state["watermark_at"], state["watermark_ids"] = row["created_at"], [row["id"]]
    else:
        state["watermark_ids"] = [*state["watermark_ids"], row["id"]]
    state["stuck_id"], state["stuck_runs"] = None, 0


def _save(db, state: dict, counts: dict, outcome: str, now: datetime) -> None:
    NC.save_state(db, watermark_at=state["watermark_at"], watermark_ids=state["watermark_ids"],
                  stuck_id=state.get("stuck_id"), stuck_runs=int(state.get("stuck_runs") or 0),
                  last_run_at=NC.stamp(now), last_outcome=outcome, last_counts=counts)


def _superseded(db, memory_id: str) -> bool:
    return db.fetchone("SELECT 1 FROM agent_memory WHERE supersedes = ? LIMIT 1",
                       (memory_id,)) is not None


def run_scan(db=None, *, now: Optional[datetime] = None, max_items: int = MAX_PER_RUN,
             budget_s: float = BUDGET_S, ask: Optional[Callable[[str], tuple[str, Any]]] = None,
             clock: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    """One scan run. Returns ``{"outcome", "counts", "code"}`` — counts and
    codes only."""
    db = NC._db(db)
    now = now or datetime.now(timezone.utc)
    ask = ask or _ask
    counts = {"read": 0, "not_read_project": 0, "inactive": 0, "screened": 0, "no_names": 0,
              "asked": 0, "names_kept": 0, "names_dropped": 0, "unusable": 0, "passed_stuck": 0,
              "forgotten": NC.purge_expired(db, now)}
    state = NC.load_state(db)
    if not state.get("projects_confirmed_at"):
        NC.file_setup_todo()
        NC.save_state(db, last_run_at=NC.stamp(now), last_outcome=NOT_CONFIRMED,
                      last_counts=counts)
        return {"outcome": NOT_CONFIRMED, "counts": counts, "code": None}
    try:
        key = NC.fingerprint_key()
    except NC.NameKeyUnavailable:
        NC.save_state(db, last_run_at=NC.stamp(now), last_outcome=NO_KEY, last_counts=counts)
        return {"outcome": NO_KEY, "counts": counts, "code": None}
    allowed = NC.read_projects(db)
    idx = NC.build_index(db)
    blocks = NC.blocks(db)
    cutoff = NC.stamp(now - timedelta(seconds=SETTLE_S))
    started = clock()
    rows = _window(db, state, cutoff, max_items)
    outcome, code = (OK if rows else NOTHING), None
    for row in rows:
        if clock() - started > budget_s:
            outcome = MORE_LEFT
            break
        if (row["confidence"] or 0) <= 0.1 or _superseded(db, row["id"]):
            counts["inactive"] += 1
        elif not row["project"] or row["project"] not in allowed:
            counts["not_read_project"] += 1
        elif is_private_context(text := _content(db, row["id"])):
            counts["screened"] += 1
        elif not worth_asking(text, idx):
            counts["no_names"] += 1
        else:
            names: list[str] = []
            stop = None
            for chunk in _chunks(text):
                counts["asked"] += 1
                kind, value = ask(chunk)
                if kind == "ok":
                    names += value
                elif kind == "unusable":
                    counts["unusable"] += 1
                else:
                    stop = (kind, value)
                    break
            if stop and stop[0] == "refused":
                outcome, code = REFUSED, str(stop[1])
                break
            if stop:                                       # a plain failure of the call
                runs = int(state.get("stuck_runs") or 0) + 1 if state.get("stuck_id") == row["id"] else 1
                if runs < STUCK_LIMIT:
                    state["stuck_id"], state["stuck_runs"] = row["id"], runs
                    outcome = FAILED
                    break
                counts["passed_stuck"] += 1                # the third night: passed, counted
                names = []
            kept: dict[str, str] = {}
            for name in names:
                why = NC.screen(name, text, idx, key, blocks)
                if why:
                    counts["names_dropped"] += 1
                    continue
                kept.setdefault(NC.normalise(name), name)
            for name in kept.values():
                NC.record(db, name, key=key, memory_id=row["id"],
                          session=NC.session_key(row["session_id"], row["source_agent"],
                                                 row["created_at"]),
                          at=row["created_at"], supersedes=row["supersedes"], now=now)
            counts["names_kept"] += len(kept)
        counts["read"] += 1
        _advance(state, row)
        _save(db, state, counts, "running", now)
    else:
        if rows and len(rows) >= max_items:
            outcome = MORE_LEFT
    _save(db, state, counts, outcome if not code else f"{REFUSED}:{code}", now)
    log.info("people-name-scan %s read=%d asked=%d kept=%d dropped=%d not_read=%d",
             outcome, counts["read"], counts["asked"], counts["names_kept"],
             counts["names_dropped"], counts["not_read_project"])
    return {"outcome": outcome, "counts": counts, "code": code}


def _summary(counts: dict) -> str:
    return ", ".join(f"{k} {v}" for k, v in counts.items() if v)


def scan_task() -> Any:
    """Daemon entry ``people-name-scan``. Busy / refused / failed nights are
    SKIPPED (the watermark stays); nothing new is a noop. Every message is
    counts and codes."""
    from okuro.system.job_status import JobSkipped, noop

    try:
        out = run_scan()
    except Exception as exc:  # noqa: BLE001 — the class only: a message may quote a name
        log.warning("people-name-scan failed: %s", type(exc).__name__)
        raise RuntimeError(f"people-name-scan failed: {type(exc).__name__}") from None
    outcome, counts = out["outcome"], out["counts"]
    if outcome == REFUSED:
        raise JobSkipped(f"the local model refused ({out['code']}); resumes next night — "
                         f"{_summary(counts) or 'nothing read'}")
    if outcome == FAILED:
        raise JobSkipped(f"the local model call failed; resumes next night — "
                         f"{_summary(counts) or 'nothing read'}")
    if outcome == NO_KEY:
        raise JobSkipped("the name fingerprint key is unavailable; nothing read")
    if outcome in (NOTHING, NOT_CONFIRMED):
        return noop("project list not ticked yet" if outcome == NOT_CONFIRMED
                    else "no new memories")
    return f"people-name-scan: {outcome} — {_summary(counts) or 'nothing kept'}"


def digest_task() -> Any:
    """Daemon entry ``people-name-digest`` (weekly): forget expired names,
    then the one todo "N new people okuro saw — add any?"."""
    from okuro.peer.people_triggers import name_digest
    from okuro.system.job_status import noop

    try:
        out = name_digest()
    except Exception as exc:  # noqa: BLE001 — the class only
        log.warning("people-name-digest failed: %s", type(exc).__name__)
        raise RuntimeError(f"people-name-digest failed: {type(exc).__name__}") from None
    if not out.get("new") and not out.get("closed"):
        return noop(f"no new names (forgotten {out.get('forgotten', 0)})")
    return f"people-name-digest: {json.dumps(out, sort_keys=True)}"


__all__ = ["BUDGET_S", "CHUNK_CHARS", "MAX_PER_RUN", "PURPOSE", "SCHEMA", "SETTLE_S",
           "STUCK_LIMIT", "SYSTEM_PROMPT", "digest_task", "run_scan", "scan_task", "worth_asking"]
