# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The chat picker (okuro-ai-abilities p5, "Chat joins"): Auto · Local
#          Quick · Local Best · the cloud assistants — and turning a choice into
#          the provider + engine a new conversation runs on. Chat is Write in
#          conversation: its local engines are the Write ability's, chosen by
#          the Write rule (ai_models.write_choice) over engines that can run NOW.
# index:
#   LABELS / GROUPS / AUTO_DETAIL
#   def local_view          (rows + runnable-now set + the Write/See ability rows)
#   def local_options       (Auto, Local Quick, Local Best)
#   def resolve             (a picker choice + first message -> provider/model)
#   def attached_items      (Made items a chat starts with -> words + has picture)
#   class NoChoice
# AGENT_HEADER_END -->
"""Auto · Local Quick · Local Best · cloud assistants.

**Words.** Labels and details never name an engine or use the internal words
(tier, context length, …). The engine behind a local choice travels only in
``details`` — the picker's folded Details.

**Runs now (C7).** A local choice is ``available`` only when the Write rule
finds an engine the cards can take now (the ability map's A12 readiness);
otherwise it says why, in the ability's own words. Because the rule picks
among engines that run now, Local Quick means "the fastest one that can
answer now" — it never offers an engine that cannot start.

**When the choice becomes an engine.** At the start of a conversation, from
its first message: Auto by :func:`okuro.ai_models.write_choice.pick_auto`;
Quick/Best by their rule, then moved to an engine whose context holds a long
first message (C3). The conversation keeps that engine.
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Optional

log = logging.getLogger("okuro.orchestrator.api.chat_picker")

AUTO, QUICK, BEST = "auto", "quick", "best"
LABELS = {AUTO: "Auto", QUICK: "Local Quick", BEST: "Local Best"}
GROUP_AUTO = "Auto"
GROUP_LOCAL = "On this computer"
GROUP_CLOUD = "Your cloud assistants"
AUTO_DETAIL = "Picks for each new chat: this computer when it can, your cloud assistant when it cannot."


class NoChoice(Exception):
    """The picked choice cannot run now; ``reason`` is user-facing."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


def local_view(*, amap: Optional[dict] = None, rows: Optional[list] = None) -> dict:
    """``{"rows", "runnable", "write", "see"}`` — the engines (qualification
    rows, text and vision), the ids that can run now, and the Write/See rows
    of the ability map."""
    if rows is None:
        from okuro.bridge.local_models import activated_models

        rows = activated_models()
    if amap is None:
        from okuro.ai_models.abilities import ability_map

        amap = ability_map()
    by = {a["id"]: a for a in amap.get("abilities") or []}
    runnable = {e["id"] for aid in ("write", "see")
                for e in ((by.get(aid) or {}).get("details") or {}).get("engines") or []
                if e.get("status") == "ready"}
    return {"rows": list(rows), "runnable": runnable,
            "write": by.get("write") or {}, "see": by.get("see") or {}}


def _row(view: dict, eid: Optional[str]) -> dict:
    return next((r for r in view["rows"] if r["id"] == eid), {})


def _details(row: dict) -> list[dict]:
    """The folded Details of a local choice: the engine and its numbers."""
    from okuro.ai_models import write_choice as W

    if not row:
        return []
    from okuro.ai_models.model_names import humanize

    d = W.describe(row)
    out = [{"label": "Engine", "value": humanize(d["name"]) or d["name"]}]
    if d.get("first_answer_s") is not None:
        out.append({"label": "First answer", "value":
                    f"{d['first_answer_s']:.0f} s from cold · {d['ttv_s']:.1f} s when loaded"})
    if d["tok_s"]:
        out.append({"label": "Speed here", "value": f"{d['tok_s']:.0f} tokens/s"})
    if d["serving_ctx"]:
        out.append({"label": "Holds", "value": f"{d['serving_ctx']:,} tokens"})
    gpus = d["gpus"] or []
    out.append({"label": "Graphics cards", "value": str(len(gpus) or 1)})
    return out


def _not_now(view: dict) -> str:
    w = view["write"]
    if w.get("state") == "ready":
        return "Waiting for the graphics card."
    return w.get("message") or w.get("label") or "Not set up on this computer yet."


def local_options(view: dict, *, warm: set[str], cloud_available: bool) -> list[dict]:
    """The three local-side rows as ChatModelOption dicts, Auto first."""
    from okuro.ai_models import write_choice as W

    rows, runnable = view["rows"], view["runnable"]
    quick = W.quick(rows, runnable=runnable)
    best = W.best(rows, runnable=runnable)
    auto = W.pick_auto(rows, runnable=runnable)
    auto_row = _row(view, auto.get("engine"))
    auto_note = ("Today: this computer." if auto["where"] == "local"
                 else "Today: your cloud assistant — " + _not_now(view).rstrip(".").lower() + ".")
    out = [{
        "provider": AUTO, "model": None, "label": LABELS[AUTO], "group": GROUP_AUTO,
        "available": auto["where"] == "local" or cloud_available,
        "detail": AUTO_DETAIL, "note": auto_note,
        "bundle_id": auto.get("engine"), "warm": auto.get("engine") in warm,
        "details": _details(auto_row),
    }]
    for key, tier, eid, detail in ((QUICK, "fast", quick, "Fastest on this computer"),
                                   (BEST, "quality", best, "Strongest on this computer")):
        row = _row(view, eid)
        if eid and not W.one_gpu(row):
            detail += " · uses both graphics cards"
        out.append({
            "provider": "local", "model": key, "label": LABELS[key], "group": GROUP_LOCAL,
            "tier": tier, "available": bool(eid), "detail": detail,
            "note": None if eid else _not_now(view),
            "bundle_id": eid, "warm": bool(eid) and eid in warm,
            "details": _details(row),
        })
    return out


def attached_items(ids: list[str], *, get: Optional[Callable[[str], Any]] = None) -> tuple[str, bool]:
    """Made items a chat starts with → ``(words for the first message,
    has_picture)``. Unknown ids are skipped."""
    if not ids:
        return "", False
    if get is None:
        from okuro.media.made import get_made as get
    lines, picture = [], False
    for aid in ids:
        it = get(aid)
        if not it:
            continue
        kind = it.get("kind")
        line = f'Attached from Made: "{it.get("name")}" ({kind}, item {it["id"]}).'
        if kind == "picture":
            picture = True
            line += (f' To look at it, call the make tool with ability "see" and '
                     f'image "{it["id"]}".')
        elif kind == "text" and it.get("text"):
            line += "\n" + str(it["text"])[:4000]
        lines.append(line)
    return "\n".join(lines), picture


def resolve(provider: str, model: Optional[str], *, message: str = "",
            has_picture: bool = False, extra_chars: int = 0,
            view: Optional[dict] = None, cloud_default: Optional[tuple] = None) -> dict:
    """A picker choice → ``{"provider", "model", "label", "reason"}``.

    ``cloud_default`` is ``(provider, model)`` of the first available cloud
    assistant (Auto's fallback). Raises :class:`NoChoice` when the choice
    cannot run now."""
    from okuro.ai_models import write_choice as W

    if provider == AUTO:
        view = view or local_view()
        d = W.pick_auto(view["rows"], text=message, has_image=has_picture,
                        runnable=view["runnable"], extra_chars=extra_chars)
        if d["where"] == "local":
            return {"provider": "local", "model": d["engine"], "label": LABELS[AUTO],
                    "reason": d["reason"]}
        if cloud_default is None:
            raise NoChoice("Nothing on this computer can answer now and no cloud "
                           "assistant is set up.")
        return {"provider": cloud_default[0], "model": cloud_default[1],
                "label": LABELS[AUTO], "reason": d["reason"]}
    if provider == "local" and model in (QUICK, BEST):
        view = view or local_view()
        pick = (W.quick if model == QUICK else W.best)(view["rows"], runnable=view["runnable"])
        if pick is None:
            raise NoChoice(f"{LABELS[model]} cannot answer now: {_not_now(view)}")
        eid, switched = W.fit_input(pick, view["rows"], text=message,
                                    runnable=view["runnable"], extra_chars=extra_chars)
        reason = ("Your message is long: it went to the engine on this computer that "
                  "holds it." if switched else None)
        return {"provider": "local", "model": eid, "label": LABELS[model], "reason": reason}
    return {"provider": provider, "model": model, "label": None, "reason": None}


__all__ = ["AUTO", "BEST", "GROUP_AUTO", "GROUP_CLOUD", "GROUP_LOCAL", "LABELS", "NoChoice",
           "QUICK", "attached_items", "local_options", "local_view", "resolve"]
