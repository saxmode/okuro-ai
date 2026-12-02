# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The GPU page for a first-time user — what okuro is doing with each
#          graphics card in plain words ("Making a video · test video 5 of 9 ·
#          new video model MOVA"), how long it will take, what comes next, a
#          timeline of what is planned, and every detail one level down. Joins
#          the GPU owner's picture (gpu_page.shape_now + gpu_words) with the
#          WORK behind each holder: ComfyUI's running prompt -> its Make job
#          (by the okuro_work id the submit carries, never by model) -> the
#          durable job -> the orchestrator task it serves.
# index:
#   KINDS / kind_of_output / kind_of_ref   (what an activity is, by output type)
#   def expected_s     (how long an item takes, from finished items, per card)
#   def plan_lanes     (a running batch's remaining items over its runtimes)
#   def build          (the plain view — pure over the gathered inputs)
#   def gather         (reads okuro's stores for build — the only I/O)
# AGENT_HEADER_END -->
"""The plain GPU view.

Owner (2026-11-05): "a user needs to see within one second what is using the
GPU(s)" — what is going on, how long it will take, what is next; the "what"
understandable for a dummy user; details on a second level, nicely laid out;
and a horizontal timeline of what is planned. Program names (ComfyUI, a
runtime, a lease) never reach the first level.

Every sentence comes from a record; an estimate says so (``≈``) and names
its basis; what okuro does not record is said as unknown, never guessed:

=====================  =========================================================
what                   where
=====================  =========================================================
holders, memory, power ``gpu_page.shape_now`` + ``gpu_words.describe`` (/now)
which item runs        ComfyUI ``/queue``: ``extra_data.okuro_work`` = Make job id
the item               ``make_jobs`` (words, state, times, ``ran_on``, gpu_wait)
its batch + task       durable ``jobs`` (kind, items, task_id, subtask_id) — the
                       Make job's owner process runs in ``okuro-job-<id>``
why                    the orchestrator task (title, source, phases)
durations              finished Make jobs of the same engine (per runtime when
                       ``ran_on`` is recorded)
the past               the lease ledger (serving spans) + finished Make jobs
who started a job      a job lease's process: the okuro job / task up its tree
lease (okuro gpu run)  (``door_caller.starter_of``), else the AI CLI session it
                       came from, by the name the user gave it
=====================  =========================================================
"""

from __future__ import annotations

import json
import logging
import re
import statistics
import time
from datetime import datetime
from typing import Callable, Optional

from okuro.bridge.local import PRIVATE_PURPOSE

log = logging.getLogger("okuro.web.gpu_plain")

# ---- what an activity is ------------------------------------------------------------

#: kind -> (verb for one, noun of one item, colour slot of the design system's
#: standard category set). Fixed order: a colour follows the KIND, never its
#: rank on the page (video is always category-1).
KINDS: dict[str, dict] = {
    "video":    {"verb": "Making a video", "noun": "video", "plural": "videos", "slot": "category-1"},
    "image":    {"verb": "Making images", "noun": "image", "plural": "images", "slot": "category-2"},
    "3d":       {"verb": "Making a 3D model", "noun": "3D model", "plural": "3D models",
                 "slot": "category-2"},
    "pictures": {"verb": "Looking at pictures", "noun": "question", "plural": "questions",
                 "slot": "category-3", "ready": "Ready to look at pictures"},
    "text":     {"verb": "Writing text", "noun": "answer", "plural": "answers", "slot": "category-4",
                 "ready": "Ready to write text"},
    "listen":   {"verb": "Turning speech into text", "noun": "recording", "plural": "recordings",
                 "slot": "category-5", "ready": "Ready to turn speech into text"},
    "speak":    {"verb": "Speaking", "noun": "voice line", "plural": "voice lines",
                 "slot": "category-5", "ready": "Ready to speak"},
    "sound":    {"verb": "Making sound", "noun": "sound", "plural": "sounds", "slot": "category-5"},
    "upscale":  {"verb": "Making a video sharper", "noun": "video", "plural": "videos", "slot": "category-1"},
    "upscale_image": {"verb": "Making a picture sharper", "noun": "picture", "plural": "pictures",
                      "slot": "category-2"},
    "other":    {"verb": "Working", "noun": "item", "plural": "items", "slot": "category-4"},
}
#: a Module's output type -> kind
_OUTPUT_KIND = {"video": "video", "image": "image", "depth": "image", "mask": "image",
                "3d": "3d", "audio": "sound", "text": "text",
                "upscale_video": "upscale", "upscale_image": "upscale_image"}
#: a model ref's capability (its first dotted part) -> kind
_REF_KIND = {"video": "video", "image": "image", "3d": "3d", "vision": "pictures",
             "text": "text", "llm": "text", "stt": "listen", "asr": "listen", "tts": "speak",
             "audio": "sound"}
#: what the hero sentence says per kind, with n items: ("making a video", "making 2 videos")
_SAY = {"video": ("making a video", "making {n} videos"),
        "image": ("making images", "making images"),
        "3d": ("making a 3D model", "making {n} 3D models"),
        "pictures": ("looking at pictures", "looking at pictures"),
        "text": ("writing text", "writing text"),
        "listen": ("turning speech into text", "turning speech into text"),
        "speak": ("speaking", "speaking"),
        "sound": ("making sound", "making sound"),
        "upscale": ("making a video sharper", "making {n} videos sharper"),
        "upscale_image": ("making pictures sharper", "making pictures sharper"),
        "other": ("working", "working")}
#: leases that are someone's own job on the card (gpu_page.allowed_by): a
#: command run with ``okuro gpu run``, a lease asked of okuro directly, the
#: legacy GPU protocol — besides models answering (serving), runtimes and
#: okuro's standing services, which have their own sections
JOB_LEASES = ("gpu-run", "lease", "legacy-protocol")
#: an AI CLI (okuro.sense.telemetry's provider ids) as a person says it
AGENT_NAMES = {"claude-code": "Claude Code", "codex": "Codex", "gemini": "Gemini CLI",
               "cursor": "Cursor", "claude-desktop": "Claude Desktop"}
#: who asked for a model, as the ledger says it -> as a person says it
#: (a gateway request carries no sender: it stays "unknown job")
CALLER_WORDS = {"visible-probe": "a model check", "activation": "a model check",
                "stt": "speech-to-text", "tts": "speech", "tts_qwen": "speech",
                "okuro-cli": "a command-line job"}
#: memory a ComfyUI keeps with no model loaded (its CUDA context): below this
#: it is EMPTY, whatever its last job was — "loaded" is said from memory only
EMPTY_RUNTIME_GB = 1.0
#: the timeline: this much past, this much ahead
PAST_S = 30 * 60
AHEAD_S = 3 * 3600
#: finished items that teach a duration: this recent
DURATION_WINDOW_S = 7 * 86400
#: the quiet window (okuro.jobs.runner): no job starts, a test batch pauses
QUIET = ((3, 30), (6, 30))


def kind_of_output(output_type: Optional[str]) -> Optional[str]:
    return _OUTPUT_KIND.get(str(output_type or "").lower())


def kind_of_ref(ref: Optional[str]) -> str:
    """A model ref (``video.mova-360p``, ``vision.qwen3vl-8b…``) -> kind."""
    head = str(ref or "").split(".", 1)[0].lower()
    return _REF_KIND.get(head, "other")


# ---- small pure helpers -------------------------------------------------------------

def _ts(iso) -> Optional[float]:
    if iso in (None, "", "None"):
        return None
    if isinstance(iso, (int, float)):
        return float(iso)
    try:
        return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _clock(ts: Optional[float]) -> str:
    return datetime.fromtimestamp(ts).strftime("%H:%M") if ts else ""


def _day(ts: Optional[float]) -> str:
    return datetime.fromtimestamp(ts).strftime("%-d %b, %H:%M") if ts else ""


def mins(s: Optional[float]) -> str:
    """Seconds as a person says them: "45 s", "26 min", "1 h 51 min"."""
    if s is None:
        return ""
    s = max(0.0, float(s))
    if s < 60:
        return f"{round(s)} s"
    m = round(s / 60)
    if m < 60:
        return f"{m} min"
    h, m = divmod(m, 60)
    return f"{h} h {m} min" if m else f"{h} h"


def span_words(values: list[float]) -> str:
    """A range of durations as said: "26 min", "22–50 min", "50 min – 1 h 10 min"."""
    lo, hi = mins(min(values)), mins(max(values))
    if lo == hi:
        return lo
    if lo.endswith(" min") and hi.endswith(" min") and " h " not in hi:
        return f"{lo[:-4]}–{hi}"
    return f"{lo} – {hi}"


def _gb(mb) -> float:
    return round(float(mb or 0) / 1024, 2)


def in_quiet(ts: float) -> bool:
    t = datetime.fromtimestamp(ts)
    hm = (t.hour, t.minute)
    return QUIET[0] <= hm < QUIET[1]


def quiet_end(ts: float) -> float:
    t = datetime.fromtimestamp(ts)
    end = t.replace(hour=QUIET[1][0], minute=QUIET[1][1], second=0, microsecond=0)
    return end.timestamp()


def quiet_bands(start: float, end: float) -> list[dict]:
    """The quiet windows that overlap [start, end] (local time)."""
    out = []
    day = datetime.fromtimestamp(start).replace(hour=0, minute=0, second=0, microsecond=0)
    for k in range(0, max(3, int((end - start) // 86400) + 2)):     # every day of a long window
        d0 = day.timestamp() + k * 86400
        a = datetime.fromtimestamp(d0).replace(hour=QUIET[0][0], minute=QUIET[0][1]).timestamp()
        b = datetime.fromtimestamp(d0).replace(hour=QUIET[1][0], minute=QUIET[1][1]).timestamp()
        if b > start and a < end:
            out.append({"start": a, "end": b,
                        "label": "Night pause — test runs wait, continue at 06:30"})
    return out


# ---- durations ----------------------------------------------------------------------

def expected_s(engine: Optional[str], runtime: Optional[str], done: list[dict],
               gpu_of: Callable[[Optional[str]], Optional[int]], names: dict) -> tuple[Optional[float], str]:
    """How long one item of ``engine`` takes on ``runtime``'s card: the median
    of finished items, the same card first (``ran_on``), else any card. ->
    (seconds or None, the basis in plain words)."""
    same = [r for r in done if r.get("engine") == engine and r.get("wall_s")]
    if not same:
        return None, "no finished item of this kind yet — no estimate"
    gpu = gpu_of(runtime)
    here = [r["wall_s"] for r in same if r.get("ran_on") and gpu_of(r["ran_on"]) == gpu]
    if here:
        card = names.get(str(gpu), "this card")
        return statistics.median(here), f"took {span_words(here)} on {card} ({len(here)} finished)"
    vals = [r["wall_s"] for r in same]
    return statistics.median(vals), f"similar items took {span_words(vals)} (the card was not recorded yet)"


def plan_lanes(lanes: dict[str, float], durations: dict[str, Optional[float]], items: list[dict],
               *, pause_at_night: bool) -> list[dict]:
    """A batch's remaining ``items`` (in order) over its runtimes: each next
    item goes to the lane that frees first. ``lanes``: runtime -> when it is
    free; ``durations``: runtime -> seconds per item. A test batch submits
    nothing in the quiet window (it continues at 06:30). -> planned blocks
    ``{runtime, item, start, end}``; nothing when a lane has no duration."""
    free = dict(lanes)
    if not free or any(durations.get(r) is None for r in free):
        return []
    out = []
    for it in items:
        rt = min(free, key=lambda r: free[r])
        start = free[rt]
        if pause_at_night and in_quiet(start):
            start = quiet_end(start)
        end = start + float(durations[rt])
        out.append({"runtime": rt, "item": it, "start": start, "end": end})
        free[rt] = end
    return out


# ---- the view -----------------------------------------------------------------------

def _model_name(lk, ref: Optional[str]) -> str:
    if not ref:
        return ""
    try:
        return lk.model_name(ref) if lk is not None else ref
    except Exception:  # noqa: BLE001
        return ref


def _humanized(raw: Optional[str]) -> str:
    """A loader file name a person can read ("seedvr2_3b_fp16" -> okuro's one
    humanizer) — never the raw file name on the page."""
    if not raw:
        return ""
    try:
        from okuro.ai_models.model_names import humanize

        return humanize(raw) or raw
    except Exception:  # noqa: BLE001
        return raw


def _kind_for_make(row: dict, lk) -> str:
    mod = None
    if lk is not None and row.get("ability"):
        try:
            mod = lk.module(row["ability"])
        except Exception:  # noqa: BLE001
            mod = None
    out = kind_of_output(((mod or {}).get("output") or {}).get("type"))
    return out or kind_of_ref(row.get("engine"))


def _batch_index(job: Optional[dict], row: dict) -> Optional[int]:
    """1-based place of a Make row in its durable job's item list (words +
    recipe version + seed — a test batch repeats words across versions)."""
    items = ((job or {}).get("args") or {}).get("items") or []
    ver = ((row.get("recipe_pin") or {}) or {}).get("version")
    for i, it in enumerate(items, 1):
        if str(it.get("words") or "") != str(row.get("words") or ""):
            continue
        if ver is not None and it.get("version") is not None and int(it["version"]) != int(ver):
            continue
        if row.get("seed") is not None and it.get("seed") is not None and \
                int(it["seed"]) != int(row["seed"]):
            continue
        return i
    return None


def _purpose(task: Optional[dict], subtask_id: Optional[str], model: str) -> Optional[dict]:
    """Why: the orchestrator task a durable job serves, in plain words."""
    if not task:
        return None
    phases = task.get("phases") or []
    try:
        n = int(str(subtask_id or "").split(".", 1)[0])
    except ValueError:
        n = int(task.get("current_phase") or 0) or None
    ph = next((p for p in phases if int(p.get("id") or 0) == n), None)
    after = next((p for p in phases if int(p.get("id") or 0) == (n or 0) + 1), None)
    onboarding = task.get("source") == "onboarding"
    started = task.get("created_at_ts")
    path = []
    if onboarding:
        path.append(f"You pressed Try on {model or task.get('title')} · {_day(started)}")
        path.append(f"okuro is testing whether it works · step {n} of {len(phases)}"
                    + (f": {ph['name']}" if ph and ph.get("name") else ""))
    else:
        path.append(f"Task “{task.get('title')}” · {_day(started)}")
        if n:
            path.append(f"step {n} of {len(phases)}" + (f": {ph['name']}" if ph and ph.get("name") else ""))
    return {"task_id": task.get("id"), "title": task.get("title"), "onboarding": onboarding,
            "step": n, "steps": len(phases), "step_name": (ph or {}).get("name"),
            "next_step": (after or {}).get("name"), "started_at": started, "path": path}


def caller_for(rt: Optional[dict], create_time: Optional[float]) -> Optional[dict]:
    """The door's record of who sent the load ComfyUI is running: the newest
    caller the door saw at most 30 s before ComfyUI took the prompt (and not
    after it). None without a time or a record — never a guess."""
    if not rt or not create_time:
        return None
    hits = [c for c in rt.get("callers") or []
            if c.get("at") and create_time - 30.0 <= float(c["at"]) <= create_time + 5.0]
    return max(hits, key=lambda c: float(c["at"])) if hits else None


#: what the page says for red / isolated work — never its model, words or purpose.
#: ONE red word (review S1, 2026-11-06): the same words okuro sends its gateway
#: from inside an isolation (X-Okuro-Purpose), so a red list run and a red
#: Studio reading read alike
PRIVATE_RUN = PRIVATE_PURPOSE


def is_private(job: Optional[dict], engine: Optional[str], lk) -> bool:
    """Red / isolated work (owner 2026-11-06: "red should be hidden"): its
    background job runs an isolation (args.isolation), or its model is one no
    ungated view shows (ai_models.hidden, via the Lookups)."""
    if ((job or {}).get("args") or {}).get("isolation"):
        return True
    hidden = getattr(lk, "hidden", None) if lk is not None else None
    if engine and callable(hidden):
        try:
            return bool(hidden(engine))
        except Exception:  # noqa: BLE001
            return False
    return False


#: how long a model's last asker still counts as "the one it works for" (s)
ASKER_FRESH_S = 15 * 60


def latest_asker(ring: Optional[list], at: float, *, busy: bool) -> Optional[dict]:
    """The newest asker the gateway recorded for a model. A model answering
    right now is working for its newest asker of the last ASKER_FRESH_S; an
    idle one names whom it last answered (any age within the ring)."""
    rows = [c for c in ring or [] if c.get("at")]
    if busy:
        rows = [c for c in rows if at - float(c["at"]) <= ASKER_FRESH_S]
    return max(rows, key=lambda c: float(c["at"])) if rows else None


#: a background job's kind -> what it is, said plainly
JOB_WORDS = {"make_set": "a list run in Make", "test_batch": "a test batch", "shell": "a script",
             "gpu": "a GPU job", "pull": "a download", "studio_flow": "a Studio flow"}


def asker_words(caller: dict, jobs: dict, tasks: dict) -> str:
    """Whom a model works for, in a few words: "the MOVA-360p onboarding",
    "a list run in Make (isolated)", "a Claude Code session", okuro's own
    reason ("Studio · reading a picture") or "okuro itself", …"""
    job = jobs.get(caller.get("job") or "")
    if is_private(job, None, None):
        return PRIVATE_RUN                 # red / isolated: never which list or task
    task = tasks.get((job or {}).get("task_id") or caller.get("task") or "")
    if task:
        return sent_for({"title": task.get("title"), "onboarding": task.get("source") == "onboarding"})
    if job:
        return JOB_WORDS.get(str(job.get("kind")), f"a {job.get('kind')} job")
    by = caller.get("by")
    if by == "page":
        return "you (Make page)" if not caller.get("from") else "you (Make page, another device)"
    if by == "chat":
        title = str(caller.get("chat_title") or "").strip()
        return f"okuro chat “{title}”" if title else "okuro chat"
    if caller.get("agent") or by == "agent":
        return agent_words(caller)
    program = str(caller.get("program") or "")
    unit = str(caller.get("unit") or "")
    if program == "claude" or "claude" in unit:
        return "a Claude Code session"
    if unit.startswith("okuro-daemon") or unit.startswith("okuro-orchestrator"):
        # okuro said why it asks (X-Okuro-Purpose: "Studio · reading a picture",
        # "private work" inside an isolation) — else just that it was okuro
        from okuro.bridge.local import clean_purpose

        return clean_purpose(caller.get("purpose")) or "okuro itself"
    return program or unit or "a program"


def purpose_of(caller: dict, jobs: dict, tasks: dict) -> Optional[dict]:
    job = jobs.get(caller.get("job") or "")
    if is_private(job, None, None):
        return None
    task = tasks.get((job or {}).get("task_id") or caller.get("task") or "")
    return _purpose(task, (job or {}).get("subtask_id"), task_subject((task or {}).get("title"))) if task else None


def task_subject(title: Optional[str]) -> str:
    """"Onboard MOVA-360p Model" -> "MOVA-360p"."""
    t = str(title or "").strip()
    t = re.sub(r"^onboard\s+", "", t, flags=re.I)
    return re.sub(r"\s+model$", "", t, flags=re.I)


def sent_for(purpose: dict) -> str:
    """What the work is FOR, in a few words: "the MOVA-360p onboarding"."""
    subj = task_subject(purpose.get("title"))
    return f"the {subj} onboarding" if purpose.get("onboarding") else f"the task “{purpose.get('title')}”"


def sent_by(caller: dict, job: Optional[dict]) -> str:
    if job:
        return "a test script of okuro's agent (a background job)"
    if caller.get("task"):
        return "okuro's agent working on a task"
    if caller.get("agent"):
        return agent_words(caller)
    return f"the program {caller.get('program') or caller.get('unit') or 'unknown'}"


def agent_words(caller: dict) -> str:
    """The AI CLI session work came from: "the Claude Code session
    “isolino-creation”" — by the name the user gave it — else "a Claude Code
    session"."""
    title = str(caller.get("agent_title") or "").strip()
    if not caller.get("agent"):
        return f"the agent session “{title}”" if title else "an agent session"
    name = AGENT_NAMES.get(str(caller.get("agent")), str(caller.get("agent")))
    return f"the {name} session “{title}”" if title else f"a {name} session"


def _subject(kind: str, model: str, onboarding: bool) -> str:
    if onboarding:
        noun = {"video": "video", "image": "image", "3d": "3D", "pictures": "vision",
                "text": "text", "listen": "speech", "speak": "voice", "sound": "sound"}.get(kind, "AI")
        return f"new {noun} model {model}" if model else "a new AI model"
    return model


def build(now: dict, data: dict, lk=None, *, at: Optional[float] = None) -> dict:  # noqa: C901
    """The plain view over ``now`` (the /api/gpu/now payload) and ``data``
    (:func:`gather`). Pure: no store is read here."""
    at = float(at if at is not None else now.get("at") or time.time())
    names = {str(k): v for k, v in (now.get("names") or {}).items()}
    cards = {int(g["index"]): g for g in now.get("gpus") or []}
    runtimes = {rt["name"]: rt for rt in now.get("runtimes") or [] if rt.get("name")}
    lease_of_rt: dict[str, dict] = {}
    for g in cards.values():
        for ln in g.get("leases") or []:
            s = str(ln.get("subject") or "")
            if s.startswith("runtime:"):
                lease_of_rt[s[8:]] = dict(ln, gpu=g["index"])

    def gpu_of(rt_name: Optional[str]) -> Optional[int]:
        rt = runtimes.get(rt_name or "")
        if rt is not None and rt.get("gpu") is not None:
            try:
                return int(rt["gpu"])
            except (TypeError, ValueError):
                return None
        ln = lease_of_rt.get(rt_name or "")
        return ln.get("gpu") if ln else None

    def gname(i) -> str:
        return names.get(str(i), f"GPU {i}")

    make = data.get("make") or []
    by_id = {r["id"]: r for r in make}
    done = [r for r in make if r.get("state") == "done" and r.get("wall_s")
            and (_ts(r.get("finished_at")) or 0) >= at - DURATION_WINDOW_S]
    jobs = data.get("jobs") or {}
    tasks = data.get("tasks") or {}
    comfy = data.get("comfy") or {}

    activities: dict[str, dict] = {}
    card_acts: dict[int, list[str]] = {i: [] for i in cards}
    used_rows: set[str] = set()
    batch_lanes: dict[str, dict[str, float]] = {}       # durable job -> runtime -> free at
    batch_durations: dict[str, dict[str, Optional[float]]] = {}
    memory_named: dict[int, list[dict]] = {i: [] for i in cards}

    starters = data.get("lease_starters") or {}

    def add_holder(ln: dict, i: int) -> None:
        """A lease measured working with no activity of its own (`holder_activity`),
        and who started it when its process says (`door_caller.starter_of`)."""
        starter = starters.get(str(ln.get("lease_id") or ""))
        job = jobs.get((starter or {}).get("job") or "") or None
        private = is_private(job, str(ln.get("subject") or ""), lk)
        a = holder_activity(ln, i, gname(i), at, private)
        if starter and not private:
            a.update(started_by(starter, ln, jobs, tasks, a["tech"]))
        activities[a["id"]] = a
        card_acts.setdefault(i, []).append(a["id"])
        memory_named.setdefault(i, []).append(
            {"kind": "other", "slot": a["slot"], "label": a["verb"], "gb": ln.get("real_gb") or 0.0})

    # ---- 1. what each ComfyUI is making (exact by okuro_work) -------------------
    for rt_name, q in comfy.items():
        run = (q or {}).get("running")
        if not run:
            continue
        gpu = gpu_of(rt_name)
        ref = str(run.get("okuro_job") or "")
        ref = ref[6:] if ref.startswith("comfy:") else ref
        row = by_id.get(str(run.get("okuro_work") or ""))
        exact = row is not None
        caller = None
        if row is None:
            same = [r for r in make if r.get("state") == "running" and r.get("engine") == ref
                    and not r.get("gpu_wait") and r["id"] not in used_rows]
            row = same[0] if len(same) == 1 else None     # ambiguous: say less, never wrong
        ln = lease_of_rt.get(rt_name) or {}
        aid = f"run:{rt_name}"
        kind = _kind_for_make(row, lk) if row else (run.get("kind") and _OUTPUT_KIND.get(run["kind"])) \
            or kind_of_ref(ref)
        model = _model_name(lk, (row or {}).get("engine") or ref) or _humanized(run.get("model_file"))
        job = jobs.get((row or {}).get("job_id") or "")
        purpose = _purpose(tasks.get((job or {}).get("task_id") or ""), (job or {}).get("subtask_id"), model)
        if row is None:
            # no okuro job label: the door recorded who sent the load (door_caller)
            caller = caller_for(runtimes.get(rt_name), run.get("create_time"))
            if caller:
                job = jobs.get(caller.get("job") or "") or None
                task = tasks.get((job or {}).get("task_id") or caller.get("task") or "")
                purpose = _purpose(task, (job or {}).get("subtask_id"),
                                   task_subject((task or {}).get("title")))
        # a make no background job runs: WHO asked is stamped on it (make.origin_now)
        origin = row.get("origin") if (row is not None and not job) else None
        if origin and not purpose:
            purpose = purpose_of(origin, jobs, tasks)        # a task's agent asked: its path
        who = asker_words(origin, jobs, tasks) if origin else None
        private = is_private(job, (row or {}).get("engine") or ref, lk) or bool(run.get("private"))
        if private:
            # red / isolated work (owner 2026-11-06 "red should be hidden"): the
            # card says WHAT kind of work occupies it, never model, words or why
            model, purpose, caller, who = "", None, None, None
        onboarding = bool(purpose and purpose["onboarding"])
        test = bool(row and row.get("mode") == "test")
        n_items = len(((job or {}).get("args") or {}).get("items") or [])
        idx = _batch_index(job, row) if (row and not private) else None
        noun = KINDS[kind]["noun"]
        if idx and n_items:
            item = _cap(f"{'test ' if test else ''}{noun} {idx} of {n_items}")
        elif test:
            item = f"Test {noun}"
        else:
            item = ""
        started = _ts((row or {}).get("started_at")) or run.get("create_time")
        exp, basis = expected_s((row or {}).get("engine") or ref, rt_name, done, gpu_of, names)
        elapsed = at - started if started else None
        left = (exp - elapsed) if (exp is not None and elapsed is not None) else None
        if row:
            used_rows.add(row["id"])
        if row and row.get("job_id"):
            batch_lanes.setdefault(row["job_id"], {})[rt_name] = (
                started + exp if (started and exp) else at)
            batch_durations.setdefault(row["job_id"], {})[rt_name] = exp
        tech = [("Program", f"{runtimes.get(rt_name, {}).get('title') or rt_name}"),
                ("Runtime", rt_name)]
        procs = ln.get("processes") or []
        if procs:
            p = max(procs, key=lambda x: x.get("used_mb") or 0)
            tech.append(("Process", f"{p.get('identity') or ''} · pid {p.get('pid')}"))
        tech.append(("Model", (row or {}).get("engine") or ref))
        if run.get("create_time"):
            tech.append(("Sent to ComfyUI", _clock(run["create_time"])))
        tech.append(("Linked by", "job number (exact)" if exact else
                     "model — the job number was not sent" if row else
                     "the door: who sent the load" if caller else "nothing — not an okuro job"))
        if caller:
            tech.append(("Sent by", " · ".join(x for x in (caller.get("program"), caller.get("unit")) if x)))
        if job and not private:
            tech.append(("Background job", f"{job.get('kind')} {job.get('id')}"))
        if private:
            tech = [t for t in tech if t[0] in ("Program", "Runtime", "Process")]
            item = PRIVATE_RUN
        activities[aid] = {
            "id": aid, "kind": kind, "slot": KINDS[kind]["slot"], "state": "working",
            "verb": KINDS[kind]["verb"], "item": item,
            "subject": (_subject(kind, model, onboarding) if row else model) if (row or model) else "",
            # the bare model name, as the waiting rows carry it (the side panel's one line)
            "model": None if private else (model or None),
            "for": (sent_for(purpose) if (caller and purpose) else who),
            "gpu": gpu, "card": gname(gpu),
            "words": (row or {}).get("words") if row and not private else None,
            "started_at": started, "elapsed_s": elapsed, "expected_s": exp, "left_s": left,
            "end_known": exp is not None, "basis": basis,
            "progress": (min(1.0, elapsed / exp) if (exp and elapsed is not None) else None),
            "memory_gb": ln.get("real_gb"), "reserved_gb": ln.get("unfilled_gb"),
            "power_pct": ln.get("sm_pct"),
            "purpose": purpose,
            "batch": None, "make_id": (row or {}).get("id"),
            "actions": ([{"label": "Stop this " + noun, "kind": "cancel_make", "target": row["id"]}]
                        if row else [{"label": "Stop the program", "kind": "runtime_stop",
                                      "target": rt_name}])
            + ([{"label": "Open the test run" if onboarding else "Open the task", "kind": "open_task",
                 "target": purpose["task_id"]}] if purpose and purpose.get("task_id") else []),
            "tech": [{"k": k, "v": v} for k, v in tech if v],
            "private": private,
            "note": (None if (row or private) else
                     "sent straight to the image maker by " + (sent_by(caller, job) if caller else "a program")
                     + " — not through okuro's job queue, so okuro knows the model but not the words"),
        }
        if gpu is not None:
            card_acts.setdefault(gpu, []).append(aid)
            memory_named.setdefault(gpu, []).append(
                {"kind": kind, "slot": KINDS[kind]["slot"], "label": KINDS[kind]["verb"],
                 "gb": ln.get("real_gb") or 0.0})

    # ---- 2. models answering (vision, text, speech): serving leases --------------
    for g in cards.values():
        for ln in g.get("leases") or []:
            if ln.get("allowed_by") != "serving":
                continue
            ref = str(ln.get("subject") or "")
            kind = kind_of_ref(ref)
            busy = int(ln.get("in_flight") or 0)
            aid = f"serve:{ln.get('lease_id')}"
            asked = str(ln.get("requested_by") or "")
            known_caller = bool(asked) and not asked.startswith("gateway")
            asked_words = CALLER_WORDS.get(asked.split(" ", 1)[0], asked)
            asker = None
            if not known_caller:
                # okuro's model gateway asked: the gateway recorded WHO asked it
                asker = latest_asker((data.get("model_callers") or {}).get(ref), at,
                                     busy=bool(busy))
                if asker:
                    asked_words, known_caller = asker_words(asker, jobs, tasks), True
            # a model whose lease is still LOADING is not ready: its asker waits
            # for the load, not for a free model (owner 2026-11-22: the writer
            # loaded 2 min 8 s while this said "Ready" and Make said "writing")
            loading = not busy and ln.get("phase") == "loading"
            since = ln.get("since")
            activities[aid] = {
                "id": aid, "kind": kind, "slot": KINDS[kind]["slot"],
                "state": "working" if busy else "loading" if loading else "ready",
                # a model nobody is asking is READY, never "writing" (owner 2026-11-05)
                "verb": (KINDS[kind]["verb"] if busy else
                         f"Loading {_model_name(lk, ref) or 'a model'}" if loading else
                         KINDS[kind].get("ready", "Ready")),
                "item": (f"answering {busy} {KINDS[kind]['noun'] if busy == 1 else KINDS[kind]['plural']}"
                         if busy else
                         "loading into memory — it answers once it is up"
                         + (f" · {mins(max(0.0, at - float(since)))} so far" if since else "")
                         if loading else "loaded, waits for a question"),
                "subject": _model_name(lk, ref), "model": _model_name(lk, ref) or None,
                "gpu": g["index"], "card": gname(g["index"]),
                "for": asked_words if known_caller else None,
                "for_unknown": not known_caller,
                "words": None, "started_at": None, "elapsed_s": None, "expected_s": None,
                "left_s": None, "end_known": False,
                "basis": "a model answers until nobody asks — its end is not planned",
                "progress": None, "memory_gb": ln.get("real_gb"), "reserved_gb": ln.get("unfilled_gb"),
                "power_pct": ln.get("sm_pct"), "batch": None,
                "actions": [{"label": "Unload", "kind": "serving_unload", "target": ref}],
                "purpose": purpose_of(asker, jobs, tasks) if asker else None,
                "tech": [{"k": "Model", "v": ref}, {"k": "Asked by", "v": asked or "unknown"}]
                + ([{"k": "Asked through the gateway by",
                     "v": " · ".join(x for x in (asker.get("program"), asker.get("unit")) if x)}]
                   if asker else [])
                + [{"k": "Process", "v": f"{p.get('identity')} · pid {p.get('pid')}"}
                   for p in (ln.get("processes") or [])[:2]],
            }
            card_acts[g["index"]].append(aid)
            memory_named[g["index"]].append(
                {"kind": kind, "slot": KINDS[kind]["slot"] if busy else None,
                 "label": (KINDS[kind]["verb"] if busy else
                           f"{_model_name(lk, ref)}, loading" if loading else
                           f"{_model_name(lk, ref)}, loaded, not working"),
                 "gb": ln.get("real_gb") or 0.0})

    # ---- 2b. any other lease the card measures working: a gpu-run job, a lease ----
    # (2026-11-07: an `okuro gpu run` voice job held 7 GB and 39 % of the big card
    # and the page said "Other programs" — okuro had granted it, by name)
    for g in cards.values():
        for ln in g.get("leases") or []:
            if ln.get("allowed_by") in ("runtime", "serving", "standing"):
                continue
            if ln.get("state") == "working":
                add_holder(ln, g["index"])
            elif ln.get("allowed_by") in JOB_LEASES:
                # only holding memory — or only booked, nothing on the card yet:
                # the card rests, the memory still has a name
                private = is_private(jobs.get((starters.get(str(ln.get("lease_id") or "")) or {})
                                              .get("job") or ""), str(ln.get("subject") or ""), lk)
                name = "Private work" if private else str(ln.get("title") or ln.get("subject") or "A job")
                if ln.get("real_gb"):
                    memory_named[g["index"]].append(
                        {"kind": "other", "slot": None, "gb": ln.get("real_gb"),
                         "label": name + ", holding memory, not computing"})
                elif ln.get("booked_gb"):
                    memory_named[g["index"]].append(
                        {"kind": "other", "slot": None, "group": "kept", "gb": float(ln["booked_gb"]),
                         "label": name + ", booked, not started yet"})

    # ---- 3. batches: what is left, planned over their runtimes --------------------
    planned: list[dict] = []
    batch_info: dict[str, dict] = {}
    for jid, job in jobs.items():
        items = ((job.get("args") or {}).get("items") or [])
        rows = [r for r in make if r.get("job_id") == jid]
        if not items or job.get("state") in _SETTLED:
            continue
        state_of: dict[int, str] = {}
        for r in rows:
            i = _batch_index(job, r)
            if i is None:
                continue
            s = r.get("state")
            if s == "done":
                state_of[i] = "done"
            elif r["id"] in used_rows:
                state_of[i] = "running"
            elif s in ("failed", "cancelled"):
                state_of[i] = state_of.get(i) or "failed"
            elif r.get("gpu_wait"):
                state_of[i] = state_of.get(i) if state_of.get(i) == "done" else "waiting"
            else:
                state_of.setdefault(i, "next")
        states = [state_of.get(i, "next") for i in range(1, len(items) + 1)]
        batch_info[jid] = {"total": len(items), "states": states,
                           "done": states.count("done"), "running": states.count("running"),
                           "waiting": states.count("waiting"), "left": states.count("next")}
        lanes = batch_lanes.get(jid)
        if lanes:
            rest = [i for i, s in enumerate(states, 1) if s in ("next", "waiting")]
            engine = next((r.get("engine") for r in rows if r.get("engine")), None)
            durs = {rt: batch_durations[jid].get(rt) or expected_s(engine, rt, done, gpu_of, names)[0]
                    for rt in lanes}
            for b in plan_lanes(lanes, durs, rest, pause_at_night=job.get("kind") == "test_batch"):
                b["job_id"] = jid
                planned.append(b)
    for a in activities.values():
        row = by_id.get(a.get("make_id") or "")
        if row and row.get("job_id") in batch_info and not a.get("private"):
            a["batch"] = dict(batch_info[row["job_id"]], plan=[
                {"n": b["item"], "card": gname(gpu_of(b["runtime"])), "start": b["start"], "end": b["end"]}
                for b in planned if b["job_id"] == row["job_id"]])
            ends = [b["end"] for b in planned if b["job_id"] == row["job_id"]]
            if ends:
                a["batch"]["done_at"] = max(ends)

    # ---- 4. waiting for room: Make rows with a GPU wait, grouped by batch ---------
    waiting: dict[str, dict] = {}
    for r in make:
        gw = r.get("gpu_wait")
        if not gw or r["id"] in used_rows or r.get("state") not in ("waiting", "running"):
            continue
        key = r.get("job_id") or f"engine:{r.get('engine')}"
        kind = _kind_for_make(r, lk)
        model = _model_name(lk, r.get("engine"))
        w = waiting.get(key)
        if w is None:
            job = jobs.get(r.get("job_id") or "")
            purpose = _purpose(tasks.get((job or {}).get("task_id") or ""), (job or {}).get("subtask_id"),
                               model)
            test = r.get("mode") == "test"
            private = is_private(job, r.get("engine"), lk)
            w = waiting[key] = {
                "id": f"wait:{key}", "kind": kind, "slot": KINDS[kind]["slot"], "state": "waiting",
                "verb": ("Making test " if test and not private else "Making ") + KINDS[kind]["plural"],
                "subject": PRIVATE_RUN if private else _subject(kind, model, bool(purpose and purpose["onboarding"])),
                "model": None if private else model, "purpose": None if private else purpose,
                "need": {}, "since": None, "tries": 0,
                "words": None if private else r.get("words"), "rows": 0,
                "batch": None if private else batch_info.get(r.get("job_id") or ""),
                "private": private,
                "actions": [{"label": "Open the test run", "kind": "open_task", "target": purpose["task_id"]}]
                if (purpose and purpose.get("task_id") and not private) else [],
            }
        w["rows"] += 1
        try:
            g = int(gw.get("gpu")) if gw.get("gpu") is not None else None
        except (TypeError, ValueError):
            g = None
        need = gw.get("need_gb")
        if g is not None and need is not None:
            w["need"][gname(g)] = max(float(need), w["need"].get(gname(g), 0.0))
        since = _ts(gw.get("since"))
        if since:
            w["since"] = min(w["since"] or since, since)
        w["tries"] = max(w["tries"], int(gw.get("tries") or 0))
    # the owner's queue: a load waiting that no Make job explains
    for q in now.get("queue") or []:
        mid = str(q.get("model_id") or "")
        if mid.startswith(("comfy:", "runtime:")):
            continue                     # a Make job's / a runtime's load: its Make row says it
        kind = kind_of_ref(mid.split(":", 1)[-1])
        waiting[f"queue:{mid}"] = {
            "id": f"wait:queue:{mid}", "kind": kind, "slot": KINDS[kind]["slot"], "state": "waiting",
            "verb": "Getting a model ready", "subject": q.get("title") or _model_name(lk, mid),
            "model": q.get("title"), "purpose": None,
            "need": {gname(g): q.get("need_gb") for g in (q.get("gpus") or []) if q.get("need_gb")},
            "since": q.get("since"), "tries": 0, "words": None, "rows": 1, "batch": None, "actions": []}

    # ---- 5. when the cards free up (for the waiting) -----------------------------
    card_free: dict[int, Optional[float]] = {}
    card_frees_gb: dict[int, float] = {}
    for i in cards:
        ends = [b["end"] for b in planned if gpu_of(b["runtime"]) == i]
        ending = [a for a in activities.values() if a["gpu"] == i and a["state"] == "working"
                  and a.get("expected_s") and a.get("started_at")]
        ends += [a["started_at"] + a["expected_s"] for a in ending]
        unknown = any(a["gpu"] == i and a["state"] == "working" and not a["end_known"]
                      for a in activities.values())
        card_free[i] = None if unknown or not ends else max(ends)
        # what those runs give back when they are done: their memory and their booking
        card_frees_gb[i] = sum(float(a.get("memory_gb") or 0) + float(a.get("reserved_gb") or 0)
                               for a in ending)
    for w in waiting.values():
        free_now = {}
        options = []
        for card, need in w["need"].items():
            i = next((k for k, v in names.items() if v == card), None)
            i = int(i) if i is not None else None
            mem = (cards.get(i) or {}).get("memory") or {}
            free_now[card] = mem.get("free_gb")
            if mem.get("free_gb") is None or i is None:
                continue
            if float(mem["free_gb"]) >= float(need) and not any(
                    a["gpu"] == i and a["state"] == "working" for a in activities.values()):
                options.append((at, card))                  # room is there: any moment
                continue
            if card_free.get(i) is None:
                continue
            # an estimate only when the runs ending there free enough for it
            if float(mem["free_gb"]) + card_frees_gb.get(i, 0.0) >= float(need):
                options.append((card_free[i], card))
        w["free"] = free_now
        w["waited_s"] = (at - w["since"]) if w.get("since") else None
        if options:
            when, card = min(options)
            w["may_start"] = {"at": when, "card": card}
        else:
            w["may_start"] = None

    # ---- 6. also on the cards: helpers, standby, your screen ----------------------
    also: list[dict] = []
    for g in cards.values():
        i = g["index"]
        for ln in g.get("leases") or []:
            s = str(ln.get("subject") or "")
            if ln.get("allowed_by") == "standing":
                svc = s.split(":", 1)[-1].removesuffix(".service")
                helper = "embed" in svc
                aid = f"always:{svc}"
                activities[aid] = {
                    "id": aid, "kind": "helper", "slot": None, "state": "always",
                    "verb": "Search helper" if helper else svc, "item": "always on",
                    "subject": ("Turns text into search vectors so okuro can find memories and code"
                                if helper else "okuro keeps it running on this card"),
                    "gpu": i, "card": gname(i), "memory_gb": ln.get("real_gb"),
                    "power_pct": ln.get("sm_pct"), "end_known": False, "actions": [],
                    "tech": [{"k": "Service", "v": svc}]}
                also.append({"id": aid, "label": f"{activities[aid]['verb'].lower()} · {gname(i)} · always on"})
                memory_named[i].append({"kind": "helper", "slot": None,
                                        "label": activities[aid]["verb"], "gb": ln.get("real_gb") or 0.0})
            elif s.startswith("runtime:"):
                rt = runtimes.get(s[8:]) or {}
                if f"run:{s[8:]}" in activities or rt.get("state") != "running":
                    continue
                if ln.get("state") == "working":
                    add_holder(ln, i)           # computing outside any run okuro knows: never "standby"
                    continue
                real = float(ln.get("real_gb") or 0.0)
                empty = real < EMPTY_RUNTIME_GB or rt.get("unloaded")
                last = (rt.get("last_job") or "").removeprefix("comfy:")
                aid = f"standby:{s[8:]}"
                off = rt.get("idle_stop_in_s")
                activities[aid] = {
                    "id": aid, "kind": "standby", "slot": None, "state": "ready",
                    "verb": ("Image maker on standby" if "comfy" in s else f"{rt.get('title') or s[8:]} on standby"),
                    "item": "empty" if empty else f"{_model_name(lk, last) or 'a model'} loaded",
                    "subject": (f"turns off at {_clock(at + off)} if unused" if off else ""),
                    "gpu": i, "card": gname(i), "memory_gb": real, "end_known": False,
                    "reserved_gb": ln.get("unfilled_gb"),
                    "actions": [{"label": "Turn off", "kind": "runtime_stop", "target": s[8:]}],
                    "tech": [{"k": "Program", "v": rt.get("title") or s[8:]}, {"k": "Runtime", "v": s[8:]}]}
                memory_named[i].append({"kind": "standby", "slot": None,
                                        "label": activities[aid]["verb"], "gb": real})
    standby = [a for a in activities.values() if a["state"] == "ready" and a["kind"] == "standby"]
    if standby:
        empties = sum(1 for a in standby if a["item"] == "empty")
        label = f"{len(standby)} image maker{'s' if len(standby) > 1 else ''} on standby" + \
            (", empty" if empties == len(standby) else "")
        also.append({"id": "standby", "label": label, "members": [a["id"] for a in standby]})
    screens: dict[int, list[dict]] = {}
    for g in cards.values():
        for p in g.get("processes") or []:
            # okuro's own desktop app draws on the screen like any other app
            if p.get("class") in ("desktop", "user_program") or \
                    (p.get("class") == "okuro" and "dashboard" in str(p.get("identity") or "")):
                screens.setdefault(g["index"], []).append(p)
    for i, ps in screens.items():
        total = round(sum(_gb(p.get("used_mb")) for p in ps), 2)
        if total < 0.05:
            continue
        power = sum(int(p.get("sm_pct") or 0) for p in ps)
        aid = f"screen:{i}"
        progs: dict[str, float] = {}
        for p in ps:
            progs[p.get("name") or p.get("identity") or "a program"] = \
                progs.get(p.get("name") or p.get("identity") or "a program", 0.0) + _gb(p.get("used_mb"))
        activities[aid] = {
            "id": aid, "kind": "screen", "slot": None, "state": "always", "verb": "Your screen & apps",
            "item": "", "subject": "", "gpu": i, "card": gname(i), "memory_gb": total, "power_pct": power,
            "end_known": False, "actions": [],
            "programs": [{"name": k, "gb": round(v, 2)} for k, v in
                         sorted(progs.items(), key=lambda kv: -kv[1])]}
        also.append({"id": aid, "label": f"your screen & apps · {gname(i)}"})
        memory_named[i].append({"kind": "screen", "slot": None, "label": "Your screen & apps", "gb": total})

    # what keeps the room on each card a waiting job needs (said when no estimate)
    for w in waiting.values():
        w["held"] = {}
        for card in w["need"]:
            i = next((int(k) for k, v in names.items() if v == card), None)
            w["held"][card] = sorted(
                ({"label": f"{a['verb']} · {a['item']}" if a.get("item") else a["verb"],
                  "gb": round(float(a.get("memory_gb") or 0) + float(a.get("reserved_gb") or 0), 1)}
                 for a in activities.values() if a.get("gpu") == i and a["state"] != "waiting"),
                key=lambda h: -h["gb"])

    # ---- 7. the timeline ----------------------------------------------------------
    t0, t1 = at - PAST_S, at + AHEAD_S
    lanes_out = []
    for i in sorted(cards):
        blocks: list[dict] = []
        for a in activities.values():
            if a["gpu"] != i or a["kind"] not in KINDS or a["state"] not in ("working", "ready"):
                continue
            start = a.get("started_at") or at
            end = (start + a["expected_s"]) if a.get("expected_s") else None
            blocks.append({"id": a["id"], "kind": a["kind"], "slot": a["slot"], "state": "now",
                           "label": _short(a), "start": max(start, t0), "end": end,
                           "open": end is None, "progress": a.get("progress")})
        for b in planned:
            if gpu_of(b["runtime"]) != i:
                continue
            row_kind = next((a["kind"] for a in activities.values()
                             if a.get("id") == f"run:{b['runtime']}"), "other")
            blocks.append({"id": f"run:{b['runtime']}", "kind": row_kind, "slot": KINDS[row_kind]["slot"],
                           "state": "plan", "label": f"{KINDS[row_kind]['noun'].capitalize()} {b['item']}",
                           "start": b["start"], "end": b["end"], "open": False})
        for p in merge_past([p for p in data.get("past") or [] if p.get("gpu") == i]):
            if (p.get("end") or at) < t0:
                continue
            blocks.append({"id": p.get("id"), "kind": p["kind"], "slot": KINDS[p["kind"]]["slot"],
                           "state": "past", "label": p.get("label") or "", "start": max(p["start"], t0),
                           "end": p.get("end") or at, "open": False})
        free = card_free.get(i)
        waits = [w for w in waiting.values() if w.get("may_start") and w["may_start"]["card"] == gname(i)]
        if waits and free is not None:
            blocks.append({"id": "waiting", "kind": "waiting", "slot": None, "state": "wait",
                           "label": f"waiting jobs may start ≈ {_clock(free)}", "start": max(free, at),
                           "end": None, "open": True})
        lanes_out.append({"gpu": i, "card": gname(i), "rows": _pack(blocks)})

    # ---- 8. per card, and the one sentence ---------------------------------------
    cards_out = []
    resting_cards: list[str] = []
    for i in sorted(cards):
        g = cards[i]
        mem = g.get("memory") or {}
        total = float(mem.get("total_gb") or g.get("total_gb") or 0) or None
        segs, used, kept, free = memory_parts(mem, memory_named.get(i, []))
        nxt = next((b for b in sorted(planned, key=lambda b: b["start"]) if gpu_of(b["runtime"]) == i), None)
        nxt_act = activities.get(f"run:{nxt['runtime']}", {}) if nxt else {}
        nxt_noun = KINDS.get(nxt_act.get("kind") or "other", KINDS["other"])["noun"]
        working = [a for a in card_acts.get(i, [])
                   if activities[a]["state"] in ("working", "loading", "ready")]
        # a card that loads a model is not resting: its asker waits for it
        resting = not any(activities[a]["state"] in ("working", "loading")
                          for a in card_acts.get(i, []))
        resting_cards.extend([gname(i)] if resting else [])
        cards_out.append({
            "index": i, "card": gname(i), "model": g.get("model"),
            "size": "big" if total and total >= max(float((c.get("memory") or {}).get("total_gb") or 0)
                                                    for c in cards.values()) else "small",
            "total_gb": total, "used_gb": used, "kept_gb": kept, "free_gb": free,
            "used_pct": round(100 * used / total) if total and used is not None else None,
            "resting": resting, "rest_note": rest_note(i, activities) if resting else None,
            "power_pct": g.get("util_pct"), "temp_c": g.get("temp_c"),
            "busy": busy_parts(g.get("util_pct"), [a for a in activities.values() if a.get("gpu") == i]),
            "memory": segs, "activities": working,
            "next": ({"verb": nxt_act.get("verb"),
                      "item": ("test " if str(nxt_act.get("item") or "").lower().startswith("test") else "")
                      + f"{nxt_noun} {nxt['item']}" + (f" of {nxt_act['batch']['total']}"
                                                       if nxt_act.get("batch") else ""),
                      "start": nxt["start"], "end": nxt["end"]} if nxt else None),
            "waiting": [w["id"] for w in waiting.values() if gname(i) in w["need"]],
        })
    failures = failure_groups(data.get("failures") or [], jobs, tasks, lk, gpu_of, gname)
    return {
        "at": at,
        "sentence": sentence(activities, waiting, resting_cards, len(cards)),
        "cards": cards_out,
        "activities": activities,
        "waiting": sorted(waiting.values(), key=lambda w: w.get("since") or at),
        "also": also,
        "failures": failures,
        "timeline": {"from": t0, "to": t1, "now": at, "night": quiet_bands(t0, t1), "lanes": lanes_out},
    }


# ---- failures: what went wrong, and the question for okuro -------------------------

#: a failure shows this long (the page's "in the last hour")
FAIL_WINDOW_S = 3600.0
#: one error, as the page and the question carry it (the full record stays in Make)
ERROR_MAX = 600


def failure_phrase(error: Optional[str]) -> str:
    """An error in a few plain words: "timed out", "never started", else
    its first clause."""
    e = " ".join(str(error or "").split())
    low = e.lower()
    if not e:
        return "failed — no reason recorded"
    if "never started" in low:
        return "never started"
    if "execution_interrupted" in low or "interrupted" in low:
        return "was stopped midway"
    if "execution error" in low:
        return "hit an error while running"
    if "timed out" in low or "timeout" in low:
        return "timed out"
    if "no gpu room" in low or "could not get room" in low:
        return "found no room on a graphics card"
    head = re.split(r"[:—\n]", e, maxsplit=1)[0].strip()
    return f"failed: {head[:60]}" if head else "failed"


def failure_groups(rows: list[dict], jobs: dict, tasks: dict, lk, gpu_of, gname) -> list[dict]:
    """Failed items of the last hour, one group per engine + kind of error —
    "2 test videos timed out" — each with what, where, when, the full error
    and ``ask``: the question okuro's chat investigates (class or this job?)."""
    groups: dict[tuple, list[dict]] = {}
    for r in rows:
        err = " ".join(str(r.get("error") or "").split())
        key = (r.get("engine"), r.get("error_class") or re.sub(r"\d+", "#", err)[:80])
        groups.setdefault(key, []).append(r)
    out = []
    for (engine, _), rs in groups.items():
        rs.sort(key=lambda r: _ts(r.get("finished_at")) or 0)
        last = rs[-1]
        kind = _kind_for_make(last, lk)
        model = _model_name(lk, engine)
        job = jobs.get(last.get("job_id") or "")
        purpose = _purpose(tasks.get((job or {}).get("task_id") or ""), (job or {}).get("subtask_id"), model)
        test = all(r.get("mode") == "test" for r in rs)
        n = len(rs)
        noun, plural = KINDS[kind]["noun"], KINDS[kind]["plural"]
        what = (f"{n} test {plural}" if n > 1 else f"A test {noun}") if test else \
            (f"{n} {plural}" if n > 1 else _cap(f"a {noun}"))
        phrase = failure_phrase(last.get("error"))
        if n > 1 and phrase.startswith("was "):
            phrase = "were " + phrase[4:]
        idx = sorted(i for i in (_batch_index(job, r) for r in rs) if i)
        total = len(((job or {}).get("args") or {}).get("items") or [])
        items = (f"{plural if len(idx) > 1 else noun} {_and(idx)} of {total}" if idx and total else "")
        cards = sorted({gname(gpu_of(r.get("ran_on"))) for r in rs if r.get("ran_on")})
        errors = sorted({" ".join(str(r.get("error") or "no reason recorded").split())[:ERROR_MAX]
                         for r in rs})
        if is_private(job, engine, lk):
            # an isolated failure: that it failed, never what or why — and no
            # question for the (cloud) chat, isolated words never leave the isolation
            out.append({"id": f"fail:private:{len(out)}", "kind": kind, "slot": KINDS[kind]["slot"],
                        "title": f"{_cap(PRIVATE_RUN)} failed" + (f" {n} times" if n > 1 else ""),
                        "subject": "",
                        "items": "", "count": n, "cards": cards,
                        "first_at": _ts(rs[0].get("finished_at")), "last_at": _ts(last.get("finished_at")),
                        "errors": [], "make_ids": [], "engine": None, "purpose": None, "ask": "",
                        "private": True})
            continue
        g = {
            "id": f"fail:{engine}:{len(out)}", "kind": kind, "slot": KINDS[kind]["slot"],
            "title": f"{what} {phrase}", "subject": _subject(kind, model, bool(purpose and purpose["onboarding"])),
            "items": items, "count": n, "cards": cards,
            "first_at": _ts(rs[0].get("finished_at")), "last_at": _ts(last.get("finished_at")),
            "errors": errors, "make_ids": [r["id"] for r in rs], "engine": engine,
            "purpose": purpose,
        }
        g["ask"] = investigate_prompt(g, rs, job)
        out.append(g)
    out.sort(key=lambda g: g["last_at"] or 0, reverse=True)
    return out


def _and(nums: list[int]) -> str:
    s = [str(x) for x in nums]
    return s[0] if len(s) == 1 else ", ".join(s[:-1]) + " and " + s[-1]


def investigate_prompt(g: dict, rows: list[dict], job: Optional[dict]) -> str:
    """The request the GPU page hands okuro's chat for one failure group:
    the facts okuro holds, and ONE question — a class-level error, or this job?"""
    pin = (rows[-1].get("recipe_pin") or {}) or {}
    p = g.get("purpose") or {}
    lines = [
        "Investigate this failure from the GPU page.",
        "",
        f"What failed: {g['title']}" + (f" ({g['items']})" if g.get("items") else "") + f" · {g['subject']}",
        "When: " + (", ".join(sorted({_clock(_ts(r.get("finished_at"))) for r in rows} - {""})) or "unknown"),
    ]
    if g.get("cards"):
        lines.append("Graphics card: " + ", ".join(g["cards"]))
    lines.append("Error: " + " | ".join(g["errors"]))
    lines.append("Make jobs: " + ", ".join(g["make_ids"]) + f" · engine {g['engine']}"
                 + (f" · recipe {pin.get('id')} v{pin.get('version')}" if pin.get("id") else ""))
    if job:
        lines.append(f"Background job: {job.get('id')} ({job.get('kind')})")
    if p.get("task_id"):
        lines.append(f"Task: {p['task_id']} “{p.get('title')}” · step {p.get('step')} of {p.get('steps')}"
                     + (f": {p['step_name']}" if p.get("step_name") else ""))
    lines += [
        "",
        "Question: is this a CLASS-level error — the same cause will hit other jobs too (a GPU-room or "
        "queue rule, a runtime, a recipe, a model) — or is it about THIS job only (its input, its words, "
        "one bad run)?",
        "Check the evidence before you answer: the Make job records and their logs, the GPU events around "
        "that time, and other jobs of the same model or recipe in the last 24 hours.",
        "Answer in plain words: what happened, the root cause with proof, class or this job, and the fix "
        "you recommend (for a class: the fix for the class). Change nothing before I say so.",
    ]
    return "\n".join(lines)


def memory_parts(mem: dict, named: list[dict]) -> tuple[list[dict], Optional[float], Optional[float],
                                                           Optional[float]]:
    """A card's memory as THREE things a person can tell apart (owner 2026-11-05:
    "89 % full" on an idle card read as a mistake — it counted reservations as
    full): IN USE (filled now — each holder, then the rest: other programs and
    the driver), KEPT, EMPTY (booked for loaded programs that may still grow,
    and okuro's safety space) and FREE (what a new job gets). -> (segments, each
    with ``group`` use|kept|free; used, kept, free GB)."""
    used, planned, safety, free = (mem.get(k) for k in ("used_gb", "planned_gb", "kept_gb", "free_gb"))
    in_use = [x for x in named if x.get("group", "use") == "use"]
    # a named booking with nothing on the card yet (a job not started) is part
    # of "booked, still empty" — said by its name, the rest stays the generic part
    booked = [x for x in named if x.get("group") == "kept" and (x["gb"] or 0) >= 0.05]
    segs = [dict(x, group="use") for x in in_use if (x["gb"] or 0) >= 0.05]
    segs.sort(key=lambda x: (x["slot"] is None, -float(x["gb"] or 0)))
    if used is not None:
        rest = round(max(0.0, float(used) - sum(float(x["gb"] or 0) for x in in_use)), 2)
        if rest >= 0.05:
            segs.append({"kind": "other", "slot": None, "label": "Other programs and the driver",
                         "gb": rest, "group": "use"})
    left = float(planned or 0)
    for x in booked:
        gb = round(min(float(x["gb"]), left), 2)
        left -= gb
        if gb >= 0.05:
            segs.append(dict(x, gb=gb, group="kept"))
    if left >= 0.05:
        segs.append({"kind": "kept", "slot": None, "label": "Kept for loaded programs, still empty",
                     "gb": round(left, 2), "group": "kept"})
    if safety:
        segs.append({"kind": "safety", "slot": None, "label": "Safety space okuro never hands out",
                     "gb": round(float(safety), 2), "group": "kept"})
    if free is not None:
        segs.append({"kind": "free", "slot": None, "label": "Free for a new job", "gb": round(float(free), 2),
                     "group": "free"})
    kept = round(float(planned or 0) + float(safety or 0), 2) if (planned is not None or safety is not None) \
        else None
    return segs, (round(float(used), 2) if used is not None else None), kept, \
        (round(float(free), 2) if free is not None else None)


def holder_activity(ln: dict, i: int, card: str, at: float, private: bool) -> dict:
    """A lease the GPU owner measures WORKING that okuro has no richer words
    for — a gpu-run job, a plain lease, a runtime computing outside any run
    okuro knows — said as what is measured: "Working", who (the lease's title),
    how hard. Its kind is not recorded, so it is "other", never guessed.

    THE CLASS IT CLOSES (2026-11-07): only ComfyUI runs and served models
    became activities, so a training job at 69 % of the card left the card
    "Resting" — on the GPU page and as a moon in the side panel."""
    since = _ts(ln.get("since"))
    return {
        "id": f"job:{ln.get('lease_id') or ln.get('subject')}", "kind": "other",
        "slot": KINDS["other"]["slot"], "state": "working", "verb": KINDS["other"]["verb"],
        "item": PRIVATE_RUN if private else "",
        "subject": "" if private else str(ln.get("title") or ln.get("subject") or ""),
        "model": None, "for": None, "for_unknown": False, "gpu": i, "card": card, "words": None,
        "started_at": since, "elapsed_s": (at - since) if since else None,
        "expected_s": None, "left_s": None, "end_known": False,
        "basis": "okuro does not know how long this job runs",
        "progress": None, "memory_gb": ln.get("real_gb"), "reserved_gb": ln.get("unfilled_gb"),
        "power_pct": ln.get("sm_pct"), "purpose": None, "batch": None, "actions": [],
        "tech": [] if private else [
            {"k": "Lease", "v": str(ln.get("subject") or "")},
            {"k": "Allowed by", "v": str(ln.get("allowed_by") or "")},
            {"k": "Asked by", "v": str(ln.get("caller") or ln.get("requested_by") or "")}],
        "private": private, "note": None,
    }


def started_by(starter: dict, ln: dict, jobs: dict, tasks: dict, tech: list[dict]) -> dict:
    """Who started a job lease, for its activity (owner 2026-11-06: "I don't see
    who started it"): ``for`` in a few words ("the Claude Code session
    “isolino-creation”", "the MOVA-360p onboarding"), the task path when a
    background job of a task started it, else a note; the starter in ``tech``."""
    who = asker_words(starter, jobs, tasks)
    purpose = purpose_of(starter, jobs, tasks)
    how = {"gpu-run": "okuro gpu run", "legacy-protocol": "the legacy GPU protocol"}.get(
        str(ln.get("allowed_by")), "a lease asked of okuro")
    extra = [{"k": "Started with", "v": how},
             {"k": "Started from", "v": " · ".join(x for x in (
                 agent_words(starter) if starter.get("agent") else None, starter.get("unit")) if x)}]
    if starter.get("agent_session"):
        extra.append({"k": "Session id", "v": starter["agent_session"]})
    return {"for": who, "purpose": purpose,
            "note": None if purpose else (f"Started by {who}. okuro gave it room on the card; "
                                          "it does not know what the job makes or how long it takes."),
            "actions": ([{"label": "Open the task", "kind": "open_task", "target": purpose["task_id"]}]
                        if purpose and purpose.get("task_id") else []),
            "tech": list(tech) + [x for x in extra if x["v"]]}


def busy_parts(util_pct, acts: list[dict]) -> list[dict]:
    """How busy the card's COMPUTE is (owner 2026-11-06: the head bar shows GPU
    usage, not memory), split by who computes: each working activity in its
    kind's colour, idle holders and the screen in grey, the rest of the measured
    load as "other programs", the remainder idle. Percent of the card; the
    parts add up to 100."""
    if util_pct is None:
        return []                             # not measured: say unknown, never "0 % busy"
    total = max(0, min(100, int(round(float(util_pct)))))
    parts: list[dict] = []
    for a in acts:
        pct = int(a.get("power_pct") or 0)
        if pct <= 0:
            continue
        working = a.get("state") == "working"
        parts.append({"label": a["verb"] if working else (a.get("subject") or a["verb"]),
                      "slot": a.get("slot") if working else None, "pct": pct, "group": "busy"})
    named = sum(p["pct"] for p in parts)
    if named > total:                         # two samples a moment apart: scale to the card's
        for p in parts:
            p["pct"] = round(p["pct"] * total / named) if named else 0
        named = sum(p["pct"] for p in parts)
    if total - named > 0:
        parts.append({"label": "Other programs", "slot": None, "pct": total - named, "group": "busy"})
    parts.append({"label": "Idle", "slot": None, "pct": 100 - total, "group": "idle"})
    return [p for p in parts if p["pct"] > 0]


def rest_note(i: int, activities: dict) -> str:
    """What a resting card still holds, in a few words."""
    mine = [a for a in activities.values() if a.get("gpu") == i]
    models = [a for a in mine if a["state"] == "ready" and a["kind"] in KINDS]
    standby = [a for a in mine if a["kind"] == "standby"]
    if models:
        n = len(models)
        return f"{n} model{'s' if n > 1 else ''} loaded, ready when asked"
    if standby:
        return "image maker on standby, nothing to do"
    return "nothing to do"


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


#: durable job states that are over (okuro.jobs.store.SETTLED)
_SETTLED = ("done", "failed", "cancelled")


def _short(a: dict) -> str:
    """A timeline block's label: "Video 5", "Pictures"."""
    item = a.get("item") or ""
    m = re.search(r"(\d+) of \d+", item)
    if m:
        return f"{KINDS[a['kind']]['noun'].capitalize()} {m.group(1)}"
    return {"pictures": "Pictures", "text": "Text", "listen": "Speech to text",
            "speak": "Speaking"}.get(a["kind"], KINDS[a["kind"]]["verb"])


#: two past spans of one kind closer than this read as one "on and off"
PAST_MERGE_S = 10 * 60


def merge_past(spans: list[dict]) -> list[dict]:
    """Past spans of one kind on one card that follow each other within
    :data:`PAST_MERGE_S` become one block, labelled "… on and off" — a model
    loaded and unloaded every few minutes is one story, not seven slivers."""
    out: list[dict] = []
    for p in sorted(spans, key=lambda p: (p["kind"], p["start"])):
        last = out[-1] if out else None
        if last and last["kind"] == p["kind"] and p["start"] - (last["end"] or p["start"]) <= PAST_MERGE_S:
            last["end"] = max(last["end"] or 0, p.get("end") or 0)
            last["n"] = last.get("n", 1) + 1
            if not last["label"].endswith("on and off"):
                last["label"] = f"{last['label']}, on and off"
            continue
        out.append(dict(p))
    return out


def _pack(blocks: list[dict]) -> list[list[dict]]:
    """Blocks into rows: one row per kind of work, then overlap-free."""
    rows: list[list[dict]] = []
    order = {"video": 0, "image": 1, "3d": 1, "sound": 2, "pictures": 3, "text": 4, "listen": 5,
             "speak": 5, "other": 6, "waiting": 0}
    for b in sorted(blocks, key=lambda b: (order.get(b["kind"], 9), b["start"])):
        for r in rows:
            last = r[-1]
            same_family = order.get(last["kind"], 9) == order.get(b["kind"], 9) or b["kind"] == "waiting"
            if same_family and (last["end"] or float("inf")) <= b["start"] + 1:
                r.append(b)
                break
        else:
            rows.append([b])
    return rows


def sentence(activities: dict, waiting: dict, resting: Optional[list[str]] = None,
             n_cards: int = 0) -> list[dict]:
    """The one sentence on top, as parts (``kind`` marks the coloured ones):
    "okuro is making 2 test videos and looking at pictures. 2 more jobs are
    waiting for space." """
    counts: dict[str, int] = {}
    tests: dict[str, int] = {}
    for a in activities.values():
        if a["state"] != "working" or a["kind"] not in KINDS:
            continue
        counts[a["kind"]] = counts.get(a["kind"], 0) + 1
        if str(a.get("item") or "").lower().startswith("test"):
            tests[a["kind"]] = tests.get(a["kind"], 0) + 1
    parts: list[dict] = []
    # a model still loading (its lease's phase): said, never "resting"
    loading = [str(a.get("subject") or "a model") for a in activities.values()
               if a["state"] == "loading"]
    if counts:
        parts.append({"text": "okuro is "})
        said = []
        for kind, n in sorted(counts.items(), key=lambda kv: list(KINDS).index(kv[0])):
            one, many = _SAY[kind]
            text = one if n == 1 else many.format(n=n)
            if tests.get(kind) == n and kind in ("video", "image", "3d"):
                text = text.replace("making a ", "making a test ").replace(f"making {n} ", f"making {n} test ")
                if kind == "image":
                    text = "making test images"
            said.append({"text": text, "kind": kind, "slot": KINDS[kind]["slot"]})
        for k, s in enumerate(said):
            if k:
                parts.append({"text": " and " if k == len(said) - 1 else ", "})
            parts.append(s)
        parts.append({"text": "."})
        if loading:
            parts.append({"text": f" It is also loading {' and '.join(loading)}."})
    elif loading:
        parts.append({"text": f"okuro is loading {' and '.join(loading)}."})
    else:
        parts.append({"text": "Both graphics cards are resting." if n_cards == 2 and len(resting or []) == 2
                      else "The graphics cards are resting." if resting and len(resting) == n_cards
                      else "Nothing is working on the graphics cards right now."})
    if counts and resting:
        parts.append({"text": f" {' and '.join(resting)} {'is' if len(resting) == 1 else 'are'} resting.",
                      "kind": "rest"})
    if waiting:
        n = len(waiting)
        parts.append({"text": f" {n} more job{'s are' if n > 1 else ' is'} waiting for space."
                      if counts else f" {n} job{'s are' if n > 1 else ' is'} waiting for space."})
    return parts


# ---- gathering (the only I/O) -------------------------------------------------------

def _owner_job(pid) -> Optional[str]:
    """The durable job a process runs in — its systemd unit ``okuro-job-<id>``."""
    try:
        with open(f"/proc/{int(pid)}/cgroup", encoding="utf-8") as fh:
            cg = fh.read()
    except (OSError, TypeError, ValueError):
        return None
    m = re.search(r"okuro-job-([0-9a-f]+)\.service", cg)
    return m.group(1) if m else None


def _comfy_running(upstream: str) -> Optional[dict]:
    """ComfyUI's running prompt: okuro_job, okuro_work, create_time, and the
    graph's facts (kind, model file, private). Upstream only — never the
    runtime's door (a read there would start it / reset its idle clock)."""
    import urllib.request

    from okuro.web.gpu_words import graph_facts

    try:
        with urllib.request.urlopen(f"{upstream.rstrip('/')}/queue", timeout=1.0) as r:
            q = json.loads(r.read())
    except Exception:  # noqa: BLE001
        return None
    running = q.get("queue_running") or []
    out: dict = {"pending": len(q.get("queue_pending") or []), "running": None}
    if running and isinstance(running[0], list) and len(running[0]) >= 3:
        entry = running[0]
        extra = entry[3] if len(entry) > 3 and isinstance(entry[3], dict) else {}
        facts = graph_facts(entry[2] if isinstance(entry[2], dict) else {})
        ct = extra.get("create_time")
        out["running"] = {"okuro_job": extra.get("okuro_job"), "okuro_work": extra.get("okuro_work"),
                          "create_time": (float(ct) / 1000.0) if ct else None, **facts}
    return out


#: a session's name is read again after this long (the page polls every 3 s)
TITLE_TTL_S = 60.0
_titles: dict[tuple[str, str], tuple[float, Optional[str]]] = {}
_SESSION_ID = re.compile(r"^[0-9A-Za-z][0-9A-Za-z_-]{7,79}$")


def agent_title(provider: str, session: str, at: float) -> Optional[str]:
    """The name the user gave an AI CLI session (Claude Code's ``/rename``), or
    None — another CLI keeps none that okuro reads. Cached ``TITLE_TTL_S``."""
    key = (provider, session)
    hit = _titles.get(key)
    if hit and at - hit[0] < TITLE_TTL_S:
        return hit[1]
    title = None
    if provider == "claude-code":
        from okuro.trace.claude_code import session_title

        path = _claude_transcript(session)
        title = session_title(path) if path else None
    _titles[key] = (at, title)
    return title


def _claude_transcript(session: str):
    """Claude Code's transcript of a session id, or None (never a path outside
    its projects folder: the id must have a session's shape)."""
    if not _SESSION_ID.match(str(session or "")):
        return None
    from okuro.trace.claude_code import TRANSCRIPT_ROOT

    return next(iter(TRANSCRIPT_ROOT.glob(f"*/{session}.jsonl")), None)


def name_sessions(callers: list, at: float) -> None:
    """Adds the name the user gave each session to the callers that came from
    one: ``agent_title`` (an AI CLI session's /rename — a session whose CLI
    the call did not state is Claude Code's when Claude Code keeps a
    transcript of exactly that id), ``chat_title`` (okuro's chat panel)."""
    chats: dict[str, Optional[str]] = {}
    for c in callers:
        if not isinstance(c, dict):
            continue
        sid = str(c.get("agent_session") or "")
        if sid and not c.get("agent") and _claude_transcript(sid) is not None:
            c["agent"] = "claude-code"
        if sid and c.get("agent"):
            title = agent_title(str(c["agent"]), sid, at)
            if title:
                c["agent_title"] = title
        if c.get("by") == "chat" and c.get("session"):
            cid = str(c["session"])
            if cid not in chats:
                chats[cid] = _chat_title(cid)
            if chats[cid]:
                c["chat_title"] = chats[cid]


def _chat_title(session: str) -> Optional[str]:
    """The title of an okuro chat session (``sessions_inline.title``), or None."""
    try:
        from okuro.db import get_db

        row = get_db().execute("SELECT title FROM sessions_inline WHERE id = ?", (session,)).fetchone()
        return (str(row[0]).strip() or None) if row and row[0] else None
    except Exception:  # noqa: BLE001
        return None


def gather(now: dict, lk=None, *, at: Optional[float] = None) -> dict:
    """Everything :func:`build` needs, read once. Every read is best-effort:
    an unreadable store gives plainer words, never a failed page."""
    at = float(at if at is not None else time.time())
    out: dict = {"comfy": {}, "make": [], "jobs": {}, "tasks": {}, "past": [], "failures": [],
                 "model_callers": {}}
    # who asked each language model lately (okuro's model gateway records it)
    try:
        import urllib.request

        from okuro.system.port_registry import local_gateway_port

        with urllib.request.urlopen(f"http://127.0.0.1:{local_gateway_port()}/okuro/callers",
                                    timeout=1.0) as r:
            out["model_callers"] = json.loads(r.read()).get("callers") or {}
    except Exception:  # noqa: BLE001 — an older gateway has no record: "unknown job"
        log.debug("gateway callers unreadable", exc_info=True)
    # ComfyUI queues
    try:
        for rt in now.get("runtimes") or []:
            if rt.get("state") == "running" and rt.get("upstream") and (lk is None or lk.is_comfy(rt)):
                q = _comfy_running(rt["upstream"])
                if q is not None:
                    out["comfy"][rt["name"]] = q
    except Exception:  # noqa: BLE001
        log.debug("comfy queues unreadable", exc_info=True)
    # who started each job lease (okuro gpu run, …): the job / task up its
    # process tree, the AI CLI session it came from
    out["lease_starters"] = {}
    try:
        from okuro.inference.door_caller import starter_of

        for g in now.get("gpus") or []:
            for ln in g.get("leases") or []:
                procs = [p for p in ln.get("processes") or [] if p.get("pid")]
                if ln.get("allowed_by") in JOB_LEASES and procs and ln.get("lease_id"):
                    p = max(procs, key=lambda x: x.get("used_mb") or 0)
                    out["lease_starters"][str(ln["lease_id"])] = starter_of(int(p["pid"]))
    except Exception:  # noqa: BLE001
        log.debug("lease starters unreadable", exc_info=True)
    # Make jobs: active + the last 7 days (durations)
    try:
        from okuro.media.make import JobStore, _owner_alive

        for row in JobStore().listed(since=at - DURATION_WINDOW_S):
            d = json.loads(row.get("data") or "{}")
            alive = row.get("state") in ("waiting", "running") and _owner_alive(
                int(row.get("owner_pid") or 0), int(row.get("owner_start") or 0))
            if row.get("state") in ("waiting", "running") and not alive:
                continue                                  # an orphan: nobody runs it
            rec = {k: d.get(k) for k in ("ability", "engine", "words", "mode", "pct", "started_at",
                                         "finished_at", "wall_s", "seed", "recipe_pin", "gpu_wait",
                                         "ran_on", "error", "error_class", "error_cause", "settings",
                                         "origin",
                                         "created_at")}
            rec.update(id=row["id"], state=row.get("state"))
            job_id = _owner_job(row.get("owner_pid")) if alive else None
            if not job_id:
                cmp_ = str(((d.get("settings") or {}) or {}).get("compare") or "")
                job_id = cmp_[3:] if cmp_.startswith("tb-") else None
            rec["job_id"] = job_id
            out["make"].append(rec)
            if rec["state"] == "failed" and (_ts(rec.get("finished_at")) or 0) >= at - FAIL_WINDOW_S:
                out["failures"].append(rec)
    except Exception:  # noqa: BLE001
        log.debug("make jobs unreadable", exc_info=True)
    # the name the user gave each session work came from (AI CLI, okuro chat)
    try:
        name_sessions([c for rt in now.get("runtimes") or [] for c in rt.get("callers") or []]
                      + [c for ring in out["model_callers"].values() for c in ring or []]
                      + list(out["lease_starters"].values())
                      + [r["origin"] for r in out["make"] if isinstance(r.get("origin"), dict)], at)
    except Exception:  # noqa: BLE001
        log.debug("session names unreadable", exc_info=True)
    # durable jobs + their tasks
    try:
        from okuro.jobs.store import JobStore as DurableStore

        callers = [c for rt in now.get("runtimes") or [] for c in rt.get("callers") or []] + \
            [c for ring in out["model_callers"].values() for c in ring or []] + \
            list(out["lease_starters"].values()) + \
            [r["origin"] for r in out["make"] if isinstance(r.get("origin"), dict)]
        wanted = {r["job_id"] for r in out["make"] if r.get("job_id")} | \
            {c["job"] for c in callers if c.get("job")}
        for j in DurableStore().list(None, limit=80):
            if j["id"] in wanted or j.get("state") in ("running", "queued"):
                out["jobs"][j["id"]] = j
    except Exception:  # noqa: BLE001
        log.debug("durable jobs unreadable", exc_info=True)
    try:
        from pathlib import Path

        from okuro.orchestrator.config import load_config
        from okuro.orchestrator.state import load_task

        tdir = Path(load_config().tasks_dir)
        caller_tasks = {c.get("task") for rt in now.get("runtimes") or [] for c in rt.get("callers") or []} | \
            {c.get("task") for ring in out["model_callers"].values() for c in ring or []} | \
            {c.get("task") for c in out["lease_starters"].values()} | \
            {r["origin"].get("task") for r in out["make"] if isinstance(r.get("origin"), dict)}
        for tid in ({j.get("task_id") for j in out["jobs"].values() if j.get("task_id")}
                    | {t for t in caller_tasks if t}):
            try:
                t = load_task(tid, tdir)
            except Exception:  # noqa: BLE001
                continue
            out["tasks"][tid] = {
                "id": tid, "title": t.title, "source": getattr(t, "source", ""),
                "created_at_ts": _naive_utc_ts(t.created_at),
                "current_phase": t.current_phase,
                "phases": [{"id": p.id, "name": p.name, "status": p.status} for p in t.phases]}
    except Exception:  # noqa: BLE001
        log.debug("tasks unreadable", exc_info=True)
    # the past on the timeline: models that answered (serving spans)
    try:
        from okuro.web.gpu_page import _db_path, lease_history

        spans: dict[str, dict] = {}
        for r in lease_history(_db_path(), at - PAST_S - 6 * 3600, at, None):
            if r.get("allowed_by") != "serving":
                continue
            s = spans.setdefault(r["lease_id"], {"gpu": r.get("gpu"), "subject": r.get("subject"),
                                                 "start": r.get("created_at"), "end": None})
            if r["kind"] != "granted":
                s["end"] = r["at"]
        for lid, s in spans.items():
            if s["end"] is None or s["end"] < at - PAST_S:
                continue                                   # still loaded: shown as now
            kind = kind_of_ref(s["subject"])
            out["past"].append({"id": f"past:{lid}", "gpu": s["gpu"], "kind": kind,
                                "label": _short({"kind": kind, "item": ""}),
                                "start": s["start"], "end": s["end"]})
        for r in out["make"]:
            if r.get("state") != "done" or not r.get("ran_on"):
                continue
            end = _ts(r.get("finished_at"))
            if not end or end < at - PAST_S:
                continue
            gpu = next((rt.get("gpu") for rt in now.get("runtimes") or [] if rt.get("name") == r["ran_on"]),
                       None)
            kind = kind_of_ref(r.get("engine"))
            out["past"].append({"id": f"make:{r['id']}", "gpu": gpu, "kind": kind,
                                "label": KINDS[kind]["noun"].capitalize(),
                                "start": _ts(r.get("started_at")) or end, "end": end})
    except Exception:  # noqa: BLE001
        log.debug("past unreadable", exc_info=True)
    return out


def _naive_utc_ts(value) -> Optional[float]:
    """An orchestrator timestamp (naive UTC ISO) as epoch seconds."""
    try:
        from datetime import timezone

        d = datetime.fromisoformat(str(value))
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d.timestamp()
    except (TypeError, ValueError):
        return None


__all__ = ["JOB_LEASES", "KINDS", "PRIVATE_RUN", "agent_title", "agent_words", "asker_words", "name_sessions", "started_by", "is_private", "build", "latest_asker", "busy_parts", "memory_parts", "rest_note", "expected_s", "failure_groups", "failure_phrase", "gather",
           "investigate_prompt", "kind_of_output", "kind_of_ref", "merge_past",
           "mins", "plan_lanes", "quiet_bands", "sentence", "span_words"]
