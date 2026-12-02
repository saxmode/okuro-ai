# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The words on the owner's phone. One Notice → {title, body}: a
#          normal sentence "this happened, it matters because …", phrased
#          differently each time. A small model writes it from the notice's
#          FACTS only; a check refuses any sentence that adds a number, names
#          a command / unit / ID / internal word, or runs long — then the
#          fixed template is used. The full details stay in okuro.
#          Identical facts reuse their words (no new call); every call is
#          counted on the humanizer's own spend budget, never the job's.
# index:
#   SYSTEM / TITLE_MAX / BODY_MAX / RECENT_KEEP / BUDGET / WORDS_KEEP / WORDS_MAX_AGE_S
#   def facts       (what the model may use — nothing else)
#   def facts_key   (the cache key: the facts without "recent")
#   def problems    (why a sentence is refused; empty = fine)
#   def template    (the fallback: the notice's own plain words)
#   class Recent    (the last bodies sent — so the next one starts differently)
#   class Words     (facts → the words used for them, bounded by count and age)
#   def humanize    (cache → facts → model → check → retry once → template)
# AGENT_HEADER_END -->
"""Humanized owner pushes.

Owner ruling 2026-11-12 (option C, supersedes "no AI for system messages"):
every message he gets is one normal sentence — what happened and why it
matters to him — and not the same pattern every time. Sources supply the
facts (``headline`` = what, ``why`` = why it matters, ``action``); the model
only turns them into a sentence. It may not invent: :func:`problems` refuses
a number that is not in the facts, any command or raw identifier, and the
internal words :mod:`okuro.notify.notice` already bans from headlines.

The model is never called under pytest unless a test injects one, and
``OKURO_NOTIFY_HUMANIZE=off`` switches it off. Any failure → :func:`template`.

Owner ruling 2026-11-13 (release 3.2.0): ON for everyone, but CACHED and under
ITS OWN budget.

- Cached: the same facts get the same words — :class:`Words`, keyed by
  :func:`facts_key` (the facts WITHOUT the "recent" bodies, which change with
  every push and would make every key new). A hit makes no call. The outcome
  is stored either way: the model's accepted words, or "template" when the
  check refused the model's words twice — asking again for the same facts
  would buy the same refusal. A writer that failed (provider down, budget
  refused) is not stored: that is about the moment, not the facts.
- Own budget: the call is counted on :data:`BUDGET` in the bridge spend guard
  (``spend_guard.budget_scope``), its own daily limit
  (``background_budget.per_task.notify-humanize``), never on the job that
  raised the notice. A refusal is final for this notice: the template is used,
  one log line, no retry.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Callable, Optional

from .notice import _JARGON, _RAW, command_problems, drop_commands, has_action, Notice

log = logging.getLogger("okuro.notify.humanize")

TITLE_MAX = 48
BODY_MAX = 240
BODY_MIN = 20
RECENT_KEEP = 8
DETAILS_MAX = 700

#: The spend-guard budget line every humanizer call is counted on.
BUDGET = "notify-humanize"
#: Cache bound. Owner notices come from a few dozen recurring problems
#: (health keys, reminders, digests) and are rate-limited per key, so 200
#: distinct fact sets cover months of pushes in well under 100 KB …
WORDS_KEEP = 200
#: … and 30 days lets daily/weekly repeats reuse their words while wording
#: written under older rules (check, prompt) ages out on its own.
WORDS_MAX_AGE_S = 30 * 86400

SYSTEM = """You write one phone notification from okuro (the owner's home AI system) to its owner.
Input: JSON facts. Output: ONLY a JSON object {"title": "...", "body": "..."}.
- body: one or two normal sentences, at most 200 characters, the way a colleague would text him: what happened, and why it matters to him.
- Use ONLY the facts in the input. Never invent causes, numbers, times or consequences. If "why" is empty and the details do not say why it matters, just say what happened.
- If "action" is given, close with it in a few words — the step and where in okuro ("have a look in the health bell"). Never list buttons or menu choices. If there is no action, do not ask him to do anything.
- Plain everyday words. No service or unit names, no file paths, no commands, no exit codes, no IDs, no technical jargon, no emoji, no greeting.
- Leave out names that only matter to a technician (program names, repo names) unless the facts are about that thing.
- Do not begin or end the body the way any of the "recent" messages do; vary the sentence shape.
- title: at most 5 words, plain, no punctuation at the end."""

_NUM = re.compile(r"\d+(?:[.,]\d+)?")
_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.M)


def facts(n: Notice, recent: Optional[list[str]] = None) -> dict:
    """What the model may use — nothing else reaches it."""
    out = {"what": n.headline, "why": n.why,
           "action": n.action if has_action(n.action) else "",
           "details": drop_commands(n.details)[:DETAILS_MAX],
           "how_urgent": n.severity}
    if recent:
        out["recent"] = list(recent)[-RECENT_KEEP:]
    return out


def facts_key(src: dict) -> str:
    """What makes two notices the same for their words: the facts and the
    prompt, never the "recent" bodies (they change with every push)."""
    keep = {k: src.get(k) for k in ("what", "why", "action", "details", "how_urgent")}
    blob = json.dumps([SYSTEM, keep], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:20]


def _numbers(text: str) -> set[str]:
    return {m.group(0).replace(",", ".") for m in _NUM.finditer(text or "")}


def problems(words: dict, src: dict) -> list[str]:
    """Why ``words`` ({title, body}) may not go to the owner; empty = fine."""
    title = str((words or {}).get("title") or "").strip()
    body = str((words or {}).get("body") or "").strip()
    out = []
    if not title:
        out.append("title is empty")
    if len(title) > TITLE_MAX:
        out.append(f"title is longer than {TITLE_MAX} characters")
    if len(body) < BODY_MIN:
        out.append("body is missing or too short")
    if len(body) > BODY_MAX:
        out.append(f"body is longer than {BODY_MAX} characters")
    if "\n" in title:
        out.append("title has more than one line")
    for where, text in (("title", title), ("body", body)):
        out += [f"{where} has {p}" for p in command_problems(text)]
        m = _JARGON.search(text)
        if m:
            out.append(f"{where} uses the internal word {m.group(0)!r}")
        for rx, what in _RAW:
            m = rx.search(text)
            if m:
                out.append(f"{where} contains {what} ({m.group(0)!r})")
    known = _numbers(" ".join(str(src.get(k) or "") for k in ("what", "why", "action", "details")))
    new = sorted(_numbers(f"{title} {body}") - known)
    if new:
        out.append(f"numbers not in the facts: {', '.join(new)}")
    return out


def template(n: Notice) -> dict:
    """The fallback: the notice's own plain words, no model."""
    parts = [p for p in (n.why, n.action if has_action(n.action) else "") if p]
    body = " ".join(" ".join(parts).split()) or n.action
    return {"title": n.headline, "body": body[:BODY_MAX], "how": "template"}


# ---- variety: what was said lately ----------------------------------------------------

def _recent_path() -> Path:
    from okuro.db.engine import okuro_home

    return okuro_home() / "notify" / "recent.json"


class Recent:
    """The last :data:`RECENT_KEEP` bodies pushed (one JSON list, flocked)."""

    def __init__(self, path: Optional[Path] = None):
        self.path = Path(path) if path is not None else _recent_path()

    def read(self) -> list[str]:
        try:
            data = json.loads(self.path.read_text() or "[]")
        except (OSError, ValueError):
            return []
        return [str(x) for x in data if isinstance(x, str)][-RECENT_KEEP:]

    def add(self, body: str) -> None:
        from okuro.system import file_lock

        with contextlib.suppress(OSError):
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path.with_suffix(".lock"), "a+") as lk:
                file_lock.lock(lk)
                try:
                    rows = (self.read() + [body])[-RECENT_KEEP:]
                    tmp = self.path.with_suffix(f".tmp{os.getpid()}")
                    tmp.write_text(json.dumps(rows))
                    tmp.replace(self.path)
                finally:
                    file_lock.unlock(lk)


# ---- reuse: the words already written for the same facts -------------------------------

def _words_path() -> Path:
    from okuro.db.engine import okuro_home

    return okuro_home() / "notify" / "words.json"


class Words:
    """facts_key → the words used for those facts (one JSON object, flocked),
    at most :data:`WORDS_KEEP` entries, none older than
    :data:`WORDS_MAX_AGE_S`."""

    def __init__(self, path: Optional[Path] = None):
        self.path = Path(path) if path is not None else _words_path()

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text() or "{}")
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def get(self, key: str, now: Optional[float] = None) -> Optional[dict]:
        row = self._load().get(key)
        ts = time.time() if now is None else now
        if not isinstance(row, dict) or ts - float(row.get("at") or 0) > WORDS_MAX_AGE_S:
            return None
        return row

    def put(self, key: str, row: dict, now: Optional[float] = None) -> None:
        from okuro.system import file_lock

        ts = time.time() if now is None else now
        with contextlib.suppress(OSError):
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path.with_suffix(".lock"), "a+") as lk:
                file_lock.lock(lk)
                try:
                    rows = {k: v for k, v in self._load().items()
                            if isinstance(v, dict)
                            and ts - float(v.get("at") or 0) <= WORDS_MAX_AGE_S}
                    rows[key] = dict(row, at=ts)
                    keep = sorted(rows, key=lambda k: float(rows[k].get("at") or 0))[-WORDS_KEEP:]
                    tmp = self.path.with_suffix(f".tmp{os.getpid()}")
                    tmp.write_text(json.dumps({k: rows[k] for k in keep}, ensure_ascii=False))
                    tmp.replace(self.path)
                finally:
                    file_lock.unlock(lk)


# ---- the model ------------------------------------------------------------------------

Writer = Callable[[str, str], str]
"""``(system_prompt, facts_json) -> raw model text``."""


class BudgetRefused(RuntimeError):
    """The humanizer's own spend budget refused the call: use the template."""


def _bridge(system: str, prompt: str) -> str:
    from okuro.bridge import spend_guard
    from okuro.bridge.invoke import invoke

    r = invoke(prompt=prompt, capability="fast-draft", system_prompt=system, tool=True,
               timeout=60)
    if spend_guard.refused(r):
        raise BudgetRefused(str(r.get("error") or "the humanizer's budget is used up"))
    if not r.get("success"):
        raise RuntimeError(str(r.get("error") or "the writer did not answer"))
    return str(r.get("output") or "")


def _parse(raw: str) -> dict:
    text = _FENCE.sub("", str(raw or "").strip())
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object in the answer")
    data = json.loads(text[start:end + 1])
    return {"title": " ".join(str(data.get("title") or "").split()).rstrip(".!:"),
            "body": " ".join(str(data.get("body") or "").split())}


def _enabled(writer: Optional[Writer]) -> bool:
    if writer is not None:
        return True
    if os.environ.get("OKURO_NOTIFY_HUMANIZE", "").lower() in ("off", "0", "false", "no"):
        return False
    return not os.environ.get("PYTEST_CURRENT_TEST")


def humanize(n: Notice, *, writer: Optional[Writer] = None,
             recent: Optional[Recent] = None, words: Optional[Words] = None) -> dict:
    """``{title, body, how}`` for the owner's phone. ``how``: ``model``,
    ``cached`` (the same facts were written before — no call) or ``template``
    (+ ``refused``: why the model's words were not used)."""
    if not _enabled(writer):
        return template(n)
    from okuro.bridge import spend_guard

    cache = words or Words()
    key = facts_key(facts(n))
    hit = cache.get(key)
    if hit is not None:
        if hit.get("how") == "model" and not problems(hit, facts(n)):
            return {"title": hit["title"], "body": hit["body"], "how": "cached"}
        if hit.get("how") == "template":
            return dict(template(n), refused=str(hit.get("refused") or "refused before"))
    store = recent or Recent()
    src = facts(n, store.read())
    write = writer or _bridge
    prompt = json.dumps(src, ensure_ascii=False)
    why: list[str] = []
    with spend_guard.budget_scope(BUDGET, item=key):
        for attempt in range(2):
            try:
                said = _parse(write(SYSTEM, prompt if attempt == 0 else
                                    prompt + "\n\nYour last answer was refused: " + "; ".join(why)
                                    + ". Write it again, fixing exactly that."))
            except BudgetRefused as exc:
                log.info("notice %s: humanizer budget used up — template used (%s)",
                         n.dedupe_key, str(exc)[:160])
                return dict(template(n), refused=f"budget: {str(exc)[:160]}")
            except Exception as exc:  # noqa: BLE001 — any failure falls back to the template
                why = [f"writer failed: {str(exc)[:160]}"]
                break
            why = problems(said, src)
            if not why:
                store.add(said["body"])
                cache.put(key, {"how": "model", "title": said["title"], "body": said["body"]})
                log.info("notice %s: phone words %r — %r", n.dedupe_key, said["title"], said["body"])
                return dict(said, how="model")
        else:  # the check refused both answers: these facts get the template from now on
            cache.put(key, {"how": "template", "refused": "; ".join(why)})
    log.info("notice %s: humanized words refused (%s) — template used", n.dedupe_key, "; ".join(why))
    return dict(template(n), refused="; ".join(why))


__all__ = ["BODY_MAX", "BUDGET", "BudgetRefused", "RECENT_KEEP", "Recent", "SYSTEM", "TITLE_MAX",
           "WORDS_KEEP", "WORDS_MAX_AGE_S", "Words", "facts", "facts_key", "humanize", "problems",
           "template"]
