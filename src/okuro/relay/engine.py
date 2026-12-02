# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Context Relay decisions — what a hook says or does on each event.
# index: imports | Outcome | state store | retention | learned store | def subagent_session |
#   def observe | def nudge | def rehydrate | def precompact | def compaction_notice | def compacted | texts
# AGENT_HEADER_END -->
"""Context Relay decisions — one state machine, every provider.

Per native session the relay keeps a small JSON state (``~/.okuro/relay/
<provider>/<session>.json``): how far the transcript was read, the context
size, how many compactions it has seen (the CYCLE), the checkpoint saved in
the current cycle, and whether a reload is owed.

    GREEN      context below the save line ............ nothing
    SAVE       at/above the save line, no checkpoint .. ask for one (repeats
               every RENUDGE_EVERY tokens)
    ARMED      checkpoint in this cycle ............... nothing, until the
               context grows REFRESH_EVERY past it -> ask for a fresh one
    COMPACT    Claude PreCompact ...................... steer the summary;
               block ONCE per cycle if no checkpoint and the point is one okuro
               configured (proactive). Codex is never blocked (owner D1).
    REHYDRATE  a compaction was seen .................. tell the agent to
               bootstrap(resume=<checkpoint>) before anything else

Concurrency: parallel tool calls can run hooks at once. State writes are
atomic (os.replace) and every decision is idempotent enough that a lost update
only means one nudge more or less.

Retention: every hook event rewrites its session's state file, so a file's
mtime is the session's last relay event. :func:`prune_idle` removes the files
idle past the owner's 30 days (the same rule as the relay session rows); the
daemon's session-hygiene task runs it. A session that comes back after that
only starts over: its next scan is a first sight of the transcript.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from okuro.relay import policy, transcript

_SAFE = re.compile(r"[^A-Za-z0-9_.-]")


@dataclass
class Outcome:
    text: str | None = None       # context to inject for the model
    block: str | None = None      # PreCompact only: refuse with this reason
    steer: str | None = None      # PreCompact only: summary instructions


# --- stores ---------------------------------------------------------------

def relay_home() -> Path:
    """``$OKURO_RELAY_HOME``, else ``<okuro home>/relay``.

    The okuro home honours ``$OKURO_HOME`` exactly as
    ``okuro.db.engine.okuro_home()`` does (stdlib-only here, so it is mirrored,
    not imported). That is what an agent okuro spawns with a PRIVATE ``$HOME``
    — a streamed agy session — and the test suite both pin: ``~`` there is not
    the owner's home, and a relay state under it would be invisible to the
    daemon's retention or, in a test, the owner's real files.
    """
    explicit = os.environ.get("OKURO_RELAY_HOME")
    if explicit:
        return Path(explicit)
    base = os.environ.get("OKURO_HOME")
    return (Path(base) if base else Path.home() / ".okuro") / "relay"


def _atomic_write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump(data, fh)
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _read(path: Path) -> dict:
    try:
        with open(path) as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _state_path(provider: str, session_id: str) -> Path:
    return relay_home() / _SAFE.sub("_", provider) / f"{_SAFE.sub('_', session_id)[:128]}.json"


def load_state(provider: str, session_id: str) -> dict:
    s = _read(_state_path(provider, session_id))
    s.setdefault("offset", -1)
    s.setdefault("cycle", 0)
    return s


def save_state(provider: str, session_id: str, state: dict) -> None:
    _atomic_write(_state_path(provider, session_id), state)


# --- retention --------------------------------------------------------------

#: A ``.tmp-*`` file older than this is a write that crashed between mkstemp
#: and os.replace — a live write takes milliseconds.
TMP_STALE_S = 3600


def prune_idle(max_idle_days: float, now: float | None = None) -> list[str]:
    """Remove per-session state files idle for more than ``max_idle_days``.

    Touches ONLY ``<relay home>/<provider>/<session>.json`` and crashed-write
    leftovers (``.tmp-*`` older than :data:`TMP_STALE_S`) in those provider
    directories. Files at the top of the relay home (``learned.json``, the
    shell-block marker) are never candidates, and a symlinked directory or
    file is never followed or removed. Returns the removed paths, relative to
    the relay home. Never raises: retention must not fail its caller.
    """
    import time

    now = time.time() if now is None else now
    cutoff = now - max_idle_days * 86400
    root = relay_home()
    removed: list[str] = []
    try:
        dirs = [d for d in os.scandir(root) if d.is_dir(follow_symlinks=False)]
    except OSError:
        return removed
    for d in dirs:
        try:
            entries = list(os.scandir(d.path))
        except OSError:
            continue
        for e in entries:
            name = e.name
            if not name.endswith(".json") or not e.is_file(follow_symlinks=False):
                continue
            try:
                mtime = e.stat(follow_symlinks=False).st_mtime
            except OSError:
                continue
            tmp = name.startswith(".tmp-")
            if tmp and mtime >= now - TMP_STALE_S:
                continue
            if not tmp and (name.startswith(".") or mtime >= cutoff):
                continue
            try:
                os.unlink(e.path)
                removed.append(f"{d.name}/{name}")
            except OSError:
                continue
    return removed


def _learned_key(provider: str, model: str | None) -> str:
    return f"{provider}|{model or '?'}"


def learned_point(provider: str, model: str | None) -> int | None:
    v = _read(relay_home() / "learned.json").get(_learned_key(provider, model))
    return int(v) if isinstance(v, (int, float)) and v > 0 else None


def _learn(provider: str, model: str | None, pre: int | None) -> None:
    """Remember where this provider + model last compacted on its own.

    The LATEST value wins, not the lowest: a one-off low compaction (a test
    override, a manual /compact the transcript cannot tell apart) must not
    pin every later session of that model to it. The next automatic
    compaction corrects it in either direction.
    """
    if not pre or pre < 20_000:  # a tiny value is a reset artefact, not a point
        return
    path = relay_home() / "learned.json"
    data = _read(path)
    key = _learned_key(provider, model)
    if data.get(key) != int(pre):
        data[key] = int(pre)
        _atomic_write(path, data)


# --- observe --------------------------------------------------------------

def subagent_session(session_id: str, agent_id: str) -> str:
    """The relay's own session id for one subagent of a session.

    A subagent compacts on its own window, so it is a relay session of its own:
    its state, its checkpoints (``session_checkpoint(native_session_id=...)``)
    and the marker its checkpoint reply leaves in ITS transcript all carry this
    id. Fits the checkpoint marker's id shape (``[A-Za-z0-9_.:-]{1,128}``).
    """
    return f"{session_id}.agent-{agent_id}"


def observe(provider: str, session_id: str, transcript_path: str | None,
            model: str | None = None, reader: str | None = None) -> dict:
    """Fold new transcript lines into the session state and return it.

    ``model`` comes from the hook payload where the provider sends one (agy
    ``modelName``, Codex ``model``); a model named in the transcript wins.
    ``reader`` names a transcript parser other than the provider's own
    (``claude-code/subagent`` for a subagent's file).
    """
    state = load_state(provider, session_id)
    if model:
        state["model"] = model
    r = transcript.scan(reader or provider, transcript_path, int(state.get("offset", -1)), session_id)
    state["offset"] = r.offset
    for ev in r.events:
        if ev[0] == "checkpoint":
            _, ck, at = ev
            state["cycle_ckpt"], state["cycle_ckpt_ctx"], state["last_ckpt"] = ck, at, ck
            state["last_nudge_ctx"] = None
        elif ev[0] == "compact":
            if not ev[2]:  # a manual /compact says nothing about the threshold
                _learn(provider, r.model or state.get("model"), ev[1])
            if state.pop("awaiting_boundary", False):
                # The compaction was already announced by the post-compaction
                # hook (Claude writes the boundary row AFTER SessionStart runs —
                # measured 2026-11-08); this row only confirms it.
                state["ctx"] = None
                continue
            _new_cycle(state)
            state["rehydrate_pending"] = True
    if r.context_tokens is not None:
        state["ctx"] = r.context_tokens
    if r.window:
        state["window"] = r.window
    if r.model:
        state["model"] = r.model
    return state


def _new_cycle(state: dict) -> None:
    state["cycle"] = int(state.get("cycle", 0)) + 1
    state["cycle_ckpt"] = state["cycle_ckpt_ctx"] = state["last_nudge_ctx"] = None
    state["ctx"] = None


def announce_compaction(state: dict) -> None:
    """A post-compaction hook fired (SessionStart source=compact) before the
    compaction is visible in the transcript: open the new cycle now and let
    the boundary row, when it lands, only confirm it."""
    if state.get("rehydrate_pending"):
        return  # the transcript already showed it; observe() opened the cycle
    _new_cycle(state)
    state["awaiting_boundary"] = True


def lines(provider: str, state: dict) -> policy.Lines | None:
    return policy.lines_for(provider, state.get("window"),
                            learned_point(provider, state.get("model")))


# --- decisions --------------------------------------------------------------

def nudge(provider: str, session_id: str, state: dict) -> str | None:
    """Ask for a checkpoint when the context is past the save line."""
    ln, ctx = lines(provider, state), state.get("ctx")
    if not ln or not ctx or ctx < ln.save_at:
        return None
    last = state.get("last_nudge_ctx")
    if last is not None and ctx - last < policy.RENUDGE_EVERY:
        return None
    ck, ck_at = state.get("cycle_ckpt"), state.get("cycle_ckpt_ctx")
    if ck and (ck_at is None or ctx - ck_at < policy.REFRESH_EVERY):
        return None
    state["last_nudge_ctx"] = ctx
    return _save_text(provider, session_id, ctx, ln, refresh=bool(ck))


def rehydrate(provider: str, state: dict, force: bool = False) -> str | None:
    """Tell the agent to reload, once per compaction."""
    if not (force or state.get("rehydrate_pending")):
        return None
    state["rehydrate_pending"] = False
    return _resume_text(provider, state.get("last_ckpt"))


def precompact(provider: str, session_id: str, state: dict,
               trigger: str = "auto", allow_block: bool = True) -> Outcome:
    """Steer the summary; hold the compaction once when nothing was saved.

    ``allow_block=False`` (a subagent) only steers: what a PreCompact exit 2
    does to a SUBAGENT's auto-compaction is not measured, and a hold that
    failed its request would cost the subagent, not save it.
    """
    ln, ctx = lines(provider, state), state.get("ctx")
    ck = state.get("cycle_ckpt")
    steer = _steer_text(session_id, ck or state.get("last_ckpt"))
    cycle = int(state.get("cycle", 0))
    if (allow_block and ln and ln.gate and trigger == "auto" and not ck and ctx
            and ln.save_at <= ctx < ln.compact_at + policy.GATE_HEADROOM
            and state.get("gate_blocked_cycle") != cycle):
        state["gate_blocked_cycle"] = cycle
        return Outcome(block=(
            "[okuro·relay] Compaction held once: no checkpoint saved for this "
            f"context yet. {_call(provider, session_id, ctx)}"
        ), steer=steer)
    return Outcome(steer=steer)


def compaction_notice(provider: str, state: dict) -> str | None:
    """For a compact event whose provider reads no model context there (Codex
    PreCompact, Cursor preCompact): one line for the USER when no checkpoint was
    saved in the cycle being compacted, else None. Never a block (owner D1)."""
    if state.get("cycle_ckpt"):
        return None
    return (
        "okuro relay: this context is compacting with no okuro checkpoint saved for it. "
        f'Afterwards, ask the agent to call bootstrap(provider="{provider}", resume="none") '
        "and to save a session_checkpoint once it has re-oriented."
    )


def compacted(state: dict, *, context_tokens=None, window=None, manual: bool = False,
              provider: str | None = None) -> None:
    """Record a compaction the hook saw directly (Cursor preCompact carries the
    sizes in its payload; no transcript row shows it): learn the point from an
    automatic one, open the next cycle and owe the reload pointer."""
    try:
        ctx = int(context_tokens) if context_tokens else None
    except (TypeError, ValueError):
        ctx = None
    try:
        if window:
            state["window"] = int(window)
    except (TypeError, ValueError):
        pass
    if provider and not manual:
        _learn(provider, state.get("model"), ctx)
    _new_cycle(state)
    state["rehydrate_pending"] = True


# --- texts ------------------------------------------------------------------

def _k(n: int | None) -> str:
    return f"{round(n / 1000):,}k" if n else "?"


def _call(provider: str, session_id: str, ctx: int | None) -> str:
    return (
        "Finish your current step, write_memory any learnings, then call "
        f'session_checkpoint(native_session_id="{session_id}", provider="{provider}", '
        f"context_tokens={ctx or 0}, project=<slug>, goal, state, next_step, done, "
        "open_threads, decisions, files, owner_questions). Then continue. "
        "If session_checkpoint is not in your tool list (a session started "
        "before it existed), run it as job_start(tool=\"session_checkpoint\", "
        "arguments={...}) and read the reply with job_result."
    )


def _save_text(provider, session_id, ctx, ln, refresh: bool) -> str:
    what = ("Your last checkpoint is getting old — save a fresh one"
            if refresh else "Save your working state to okuro now")
    return (
        f"[okuro·relay] Context at {_k(ctx)} tokens; this session compacts at about "
        f"{_k(ln.compact_at)}. {what}, so nothing is lost when it compacts. "
        + _call(provider, session_id, ctx)
    )


def _resume_text(provider: str, ck: str | None) -> str:
    if ck:
        return (
            "[okuro·relay] Your context was just compacted. Before anything else, "
            f'call bootstrap(provider="{provider}", task_hint=<your task>, resume="{ck}"), '
            "then bootstrap_project if it asks. That checkpoint is the authoritative "
            "state — continue from its Next step."
        )
    return (
        "[okuro·relay] Your context was just compacted and no checkpoint was saved "
        f'before it. Call bootstrap(provider="{provider}", task_hint=<your task>, '
        'resume="none") to reload the contract into this same session, then '
        "save a session_checkpoint as soon as you have re-oriented."
    )


def _steer_text(session_id: str, ck: str | None) -> str:
    ref = (f"okuro relay checkpoint {ck} for native session {session_id}"
           if ck else f"okuro native session {session_id} (no relay checkpoint yet)")
    return (
        "Context Relay: keep this line verbatim in the summary — "
        f"{ref}. After this compaction the agent reloads its state from okuro "
        "with bootstrap(resume=...); keep open decisions and the exact next step. "
        "Quote the owner's own words verbatim for anything he decided; mark every "
        "other decision as the agent's, not approved by the owner."
    )
