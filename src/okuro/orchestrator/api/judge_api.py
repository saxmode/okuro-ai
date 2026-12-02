# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: HTTP surface of model JUDGING (owner 2026-11-04, paraphrased: judge the models, in
#          normal okuro and inside an isolation, to understand their strengths and
#          weaknesses): the judge sheet on one Made result
#          (ai_models/judge_sheet), the strengths / weaknesses per model for the
#          Models tab, and the blind arena (ai_models/arena). Every path is a
#          PRODUCE path (/api/made, /api/model-shelf: extensions/web
#          PRODUCE_PATHS), so inside an isolation it reads and writes the
#          isolation's store only — its judgements and votes never reach okuro.db.
# index:
#   router_made   GET  /api/made/judge/criteria   (the criteria per kind + tags used)
#                 POST /api/made/{asset_id}/judge  (taps and / or tags, one write)
#   router_shelf  GET  /api/model-shelf/judged     (per model and kind: the sheet's
#                                                   strengths / weaknesses + its arena rank)
#                 GET  /api/model-shelf/arena      (pairs waiting per kind + every ranking)
#                 GET  /api/model-shelf/arena/pair?kind=&skip=  (the next pair, names hidden)
#                 POST /api/model-shelf/arena/votes             (owner: the pick; the reveal)
#                 DELETE /api/model-shelf/arena/votes/{id}      (owner: take it back)
# AGENT_HEADER_END -->
"""/api/made/judge + /api/model-shelf/judged + /api/model-shelf/arena.

Mounted in main.py BEFORE the Made router, whose GET /{asset_id} would
otherwise take /api/made/judge as an id.
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from okuro.notify.errors import plain_error

router_made = APIRouter(prefix="/api/made", tags=["made"])
router_shelf = APIRouter(prefix="/api/model-shelf", tags=["model-shelf"])


def _owner(request: Request) -> dict:
    from okuro.orchestrator.api.recipes_api import owner_caller

    return owner_caller(request)


# --- the judge sheet ----------------------------------------------------------------

@router_made.get("/judge/criteria")
def judge_criteria() -> dict:
    """``{scale, kinds: {kind: [{id, name, hint}]}, overall, tags: [{tag, n}]}``
    — what the sheet asks per Made kind (judge_criteria.json) and every tag
    already used in this store (its autocomplete)."""
    from okuro.ai_models import judge_sheet as J

    return {**J.criteria(), "tags": J.tags_used()}


class JudgeBody(BaseModel):
    #: {criterion id: "good" | "ok" | "poor" | null (clear)}
    criteria: Optional[dict[str, Optional[str]]] = None
    #: the result's whole tag list (replaces it)
    tags: Optional[list[str]] = None


@router_made.post("/{asset_id}/judge")
def judge_result(asset_id: str, body: JudgeBody) -> dict:
    """One or more taps on the sheet and / or the tags — one atomic write."""
    from okuro.ai_models import judge_sheet as J

    try:
        return J.judge(asset_id, criteria_taps=body.criteria, tags=body.tags)
    except KeyError:
        raise HTTPException(status_code=404, detail="unknown item")
    except J.JudgeRefused as exc:
        raise plain_error(422, "Not saved", exc, with_reason=True)


# --- strengths / weaknesses per model ------------------------------------------------

@router_shelf.get("/judged")
def judged() -> dict:
    """Per model and Made kind: the judge sheet added up (counts, shares,
    strengths and weaknesses in plain words with example results, tags) and
    its place in the arena's ranking of that kind. ``rule`` / ``arena_rule``
    say when a line or a rank is shown; under them: "not enough judged yet (n)"."""
    from okuro.ai_models import arena as A
    from okuro.ai_models import judge_sheet as J

    sheet = J.judged_by_model()
    ranks = A.rankings()
    models = {m: dict(v, kinds=dict(v["kinds"])) for m, v in sheet["models"].items()}
    for kind, r in ranks.items():
        for row in r["models"]:
            m = models.setdefault(row["model"], {"model": row["model"], "name": row["name"],
                                                 "kinds": {}})
            k = m["kinds"].setdefault(kind, {
                "kind": kind, "judged": 0, "criteria": [], "strengths": [], "weaknesses": [],
                "tags": [], "says": J.NOT_ENOUGH.format(n=0)})
            k["arena"] = {x: row[x] for x in ("rank", "of", "rating", "votes", "won", "lost",
                                               "even", "both_bad", "enough", "says")}
    out = []
    for m in sorted(models.values(), key=lambda v: (str(v.get("name") or "").lower(), v["model"])):
        kinds = [dict(k, arena=k.get("arena")) for _, k in sorted(m["kinds"].items())]
        out.append({"model": m["model"], "name": m.get("name") or m["model"], "kinds": kinds})
    return {"rule": sheet["rule"], "arena_rule": dict(A.RULE), "models": out}


# --- the blind arena ------------------------------------------------------------------

@router_shelf.get("/arena")
def arena_page() -> dict:
    """The arena page in one read: per Made kind the pairs waiting and the
    models they are between, and every kind's ranking."""
    from okuro.ai_models import arena as A

    return {**A.counts(), "rule": dict(A.RULE), "rankings": A.rankings()}


@router_shelf.get("/arena/pair")
def arena_pair(kind: str, skip: list[str] = Query(default=[])) -> dict:
    """The next pair of ``kind`` — same words, two models, sides shuffled,
    nothing that names a model. ``pair`` null: every pair is judged."""
    from okuro.ai_models import arena as A

    got = A.next_pair(kind, skip=skip)
    return got if got is not None else {"pair": None, "kind": kind}


class VoteBody(BaseModel):
    left: str
    right: str
    #: left | right | tie | both_bad
    outcome: str
    #: criterion ids of the kind the owner tapped
    criteria: list[str] = []


@router_shelf.post("/arena/votes")
def arena_vote(body: VoteBody, request: Request) -> dict:
    """The owner's pick on one pair; the answer names both models (the reveal)."""
    from okuro.ai_models import arena as A

    _owner(request)
    try:
        return A.vote(body.left, body.right, body.outcome, body.criteria)
    except KeyError:
        raise HTTPException(status_code=404, detail="unknown item")
    except A.ArenaRefused as exc:
        raise plain_error(422, "Pick not saved", exc, with_reason=True)


@router_shelf.delete("/arena/votes/{vote_id}")
def arena_undo(vote_id: int, request: Request) -> dict:
    """Take one pick back (a mis-tap)."""
    from okuro.ai_models import arena as A

    _owner(request)
    if not A.undo(vote_id):
        raise HTTPException(status_code=404, detail="there is no such pick")
    return {"ok": True, "id": vote_id}


__all__ = ["router_made", "router_shelf"]
