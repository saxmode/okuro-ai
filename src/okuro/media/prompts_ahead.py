# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Writing many prompts AHEAD of their pictures — the ONE pipeline a
#          list run (jobs/make_set) and "More of this" with a count
#          (make.MakeQueue._write_ahead) share, in normal mode and inside an
#          isolation alike (owner 2026-11-04: "the prompt writing doesn't
#          stream back to the job … it needs to behave the same way in normal
#          mode"). Each prompt goes through its steps — an isolation's word
#          check on the words, the writer, the check on what was written — and
#          is KEPT (shown) the moment it passed, so the page counts them up one
#          by one; one that is refused is dropped at once and the others go on.
#          Owner decision A (2026-11-03: the writer and the age judge evicted
#          each other, ~2 loads per prompt) is honoured by MEASUREMENT, not by
#          assumption: after every unit the GPU broker's own record says
#          whether a lease was evicted while it ran. Nothing evicted — the
#          models it asked share the cards — the next unit is ONE prompt
#          (stream). Something evicted (or the broker unreadable) — the next
#          unit is a chunk of :data:`CHUNK_SIZE` prompts, each step over the
#          whole chunk, so each model loads once per chunk. The first unit is
#          one prompt: its loads are the question, the record the answer.
# index: STREAM / CHUNK / CHUNK_SIZE | class Step | def evictions (the broker's record)
#        | def stream_prompts (the pipeline) | REFUSED_AHEAD / refused_ahead (a prompt the
#        check refused before it was made, as its row and its take say it)
# AGENT_HEADER_END -->
"""Write prompts ahead — one at a time while nothing is evicted, else in chunks."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional

log = logging.getLogger("okuro.media.prompts_ahead")

STREAM, CHUNK = "stream", "chunk"
#: prompts per unit while a load evicts another model (owner's ask: about 8)
CHUNK_SIZE = 8
#: what a row's or a take's failure says when the check refused its prompt
#: before anything was made (the check's own words follow)
REFUSED_AHEAD = "Refused before it was made: "


def refused_ahead(error: Any) -> bool:
    """Is ``error`` (a row's or a take's recorded failure) a refusal of its
    prompt before it was made (:data:`REFUSED_AHEAD`)?"""
    return isinstance(error, str) and error.startswith(REFUSED_AHEAD)


@dataclass(frozen=True)
class Step:
    """One step every prompt goes through: ``run(item, carried) -> carried``
    (the first step gets None). Raising drops the item at this step —
    ``dropped(item, name, exc)`` says what that means for it."""

    name: str
    run: Callable[[Any, Any], Any]


def evictions(since: float) -> Optional[list[str]]:
    """The GPU broker's record: every model it evicted at or after ``since``
    (epoch seconds) as ``"<model> on GPU <n>"``; None when the record cannot
    be read."""
    try:
        from okuro.inference.broker import Broker

        return [f"{ln.model_id} on GPU {ln.gpu_index}" for ln in Broker().evicted_since(since)]
    except Exception as exc:  # noqa: BLE001 — unknown: the caller stays careful
        log.debug("write ahead: eviction record not read: %s", exc)
        return None


def _units(n: int) -> str:
    return f"{n} prompt" if n == 1 else f"{n} prompts"


def stream_prompts(items: list, steps: list[Step], *, keep: Callable[[Any, Any], None],
                   dropped: Callable[[Any, str, BaseException], None],
                   stop: Optional[Callable[[], bool]] = None,
                   evicted: Optional[Callable[[float], Optional[list[str]]]] = None,
                   clock: Callable[[], float] = time.time, name: str = "prompts",
                   on_step: Optional[Callable[[list, str], None]] = None) -> list[str]:
    """Run ``items`` through ``steps`` and ``keep(item, carried)`` each one
    the moment its last step passed. Unit by unit: one item while the last
    unit evicted nothing on the GPUs, else :data:`CHUNK_SIZE` items (each
    step over the whole unit before the next). ``stop()`` true before a unit
    (the owner paused): the rest is left. Never raises for an item — a step
    that raises calls ``dropped``. Returns log lines: the mode and why, every
    change of it, and a closing count. ``evicted(since)``: the eviction
    record (default :func:`evictions`, the GPU broker's). ``on_step(items,
    name)``: told before a step runs over the items still in it — what a
    page shows as each prompt's step (owner 2026-11-04: writing, checking);
    it never stops the pipeline."""
    evicted = evicted or evictions
    lines: list[str] = []
    mode, said = STREAM, None
    done = {STREAM: 0, CHUNK: 0}
    i = 0
    while i < len(items):
        if stop is not None and stop():
            lines.append(f"{name}: stopped with {_units(len(items) - i)} not written")
            break
        size = 1 if mode == STREAM else CHUNK_SIZE
        unit, first = items[i:i + size], i
        i += len(unit)
        began = clock()
        alive = [(it, None) for it in unit]
        for step in steps:
            if on_step is not None and alive:
                try:
                    on_step([it for it, _ in alive], step.name)
                except Exception as exc:  # noqa: BLE001 — only what the page shows misses it
                    log.debug("write ahead: step %s not told: %s", step.name, exc)
            ahead = []
            for it, carried in alive:
                try:
                    ahead.append((it, step.run(it, carried)))
                except Exception as exc:  # noqa: BLE001 — this item only
                    dropped(it, step.name, exc)
            alive = ahead
        for it, carried in alive:
            keep(it, carried)
        done[mode] += len(unit)
        if i >= len(items):
            break
        got = evicted(began)
        nxt = CHUNK if got is None or got else STREAM
        span = (f"item {first + 1}" if len(unit) == 1
                else f"items {first + 1}–{first + len(unit)}")
        why = ("the GPU broker's record could not be read" if got is None
               else f"while {span} ran the broker evicted {', '.join(got)}" if got
               else f"the broker evicted nothing while {span} ran")
        if nxt != said:
            how = "one by one" if nxt == STREAM else f"in chunks of {CHUNK_SIZE}"
            line = f"{name}: from item {i + 1} {how} — {why}"
            lines.append(line)
            log.info("write ahead: %s", line)
            said = nxt
        mode = nxt
    lines.append(f"{name}: {done[STREAM]} one by one, {done[CHUNK]} in chunks of {CHUNK_SIZE}")
    return lines


__all__ = ["CHUNK", "CHUNK_SIZE", "REFUSED_AHEAD", "STREAM", "Step", "evictions",
           "refused_ahead", "stream_prompts"]
