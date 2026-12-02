# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: HTTP surface of the ability map — what this computer can do, as eight
#          abilities with one of four states each (the Abilities / Make pages
#          consume it), plus the Abilities tab (p4): the page in one read,
#          removing an engine and adding it again (both consent-gated), the
#          90-day auto-remove setting (default off) and first run.
# index:
#   router
#   GET  /api/abilities
#   POST /api/abilities/notices/{engine_id}/seen
#   GET  /api/abilities/overview
#   POST /api/abilities/unused/remove  (no known use -> recycle bin; consent-gated)
#   GET  /api/abilities/recycle · POST /api/abilities/recycle/{id}/put-back
#   POST /api/abilities/recycle/empty  (delete for good; consent-gated)
#   GET  /api/abilities/{ability}/setup   (the set-up card's size, free, time, fit, add-again)
#   GET  /api/abilities/engines/{engine_id}/removal
#   POST /api/abilities/engines/{engine_id}/remove
#   POST /api/abilities/engines/{engine_id}/add-again
#   GET  /api/abilities/settings · PUT /api/abilities/settings
#   GET  /api/abilities/prompt-assistant · PUT /api/abilities/prompt-assistant
#   GET  /api/abilities/first-run · POST /api/abilities/first-run/start
#   GET  /api/abilities/first-run/status · POST /api/abilities/first-run/dismiss
#   p6 "can get better" + "best for X":
#   GET  /api/abilities/better · POST /api/abilities/better/scan
#   PUT  /api/abilities/better/settings        (pre-test downloads; default off)
#   POST /api/abilities/better/decide · POST /api/abilities/better/later
#   GET  /api/abilities/best-for?q=            (pick, reason, measured speed, compare set)
#   GET  /api/abilities/{ability}/better       (the upgrade card + three past prompts)
#   POST /api/abilities/{ability}/better/compare  (side by side: current vs new)
#   POST /api/abilities/{ability}/compare      (Compare: same words, top 2-3 engines)
# AGENT_HEADER_END -->
"""/api/abilities — the ability map (okuro.abilities/v1).

Its own prefix on purpose: ``/api/models/{model_id:path}`` (models_api) is a
catch-all that would swallow any ``/api/models/abilities`` literal registered
after it — the same shadowing that already hides models_api's list route
behind web/app.py's ``GET /api/models``.
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from okuro.notify.errors import plain_error

router = APIRouter(prefix="/api/abilities", tags=["abilities"])


@router.get("")
def get_abilities() -> dict:
    """The eight abilities, each with one state, its engines under ``details``."""
    from okuro.ai_models.abilities import ability_map

    return ability_map()


@router.post("/notices/{engine_id}/seen")
def notice_seen(engine_id: str) -> dict:
    """Record that the "We kept the old one" notice for ``engine_id`` was shown."""
    from okuro.ai_models.abilities import mark_notice_seen

    if not mark_notice_seen(engine_id):
        raise HTTPException(status_code=404, detail=f"no tested engine {engine_id!r}")
    return {"ok": True, "engine": engine_id}


# --- p4: the Abilities tab --------------------------------------------------------

@router.get("/overview")
def overview() -> dict:
    """Cards, space bar, ranked cleanup, the 90-day setting, first-run due."""
    from okuro.ai_models.ability_page import overview as build

    return build()


# --- p6: can get better, best for X ---------------------------------------------

@router.get("/better")
def better_state() -> dict:
    """Every offer with its state (waiting / testing / offered / decided /
    faded / failed), the pre-test setting, and the offers the page shows."""
    from okuro.ai_models import better as B

    data = B.load_state()
    return {"settings": B.settings(), "offers": list(data["offers"].values()),
            "page": B.page_offers()}


@router.post("/better/scan")
def better_scan() -> dict:
    """Run the ability-tied scan now: which candidates count, and why the rest
    do not. Downloads nothing."""
    from okuro.ai_models import better as B

    res = B.scan()
    return {"counted": res["counted"], "skipped": res["skipped"]}


class BetterSettings(BaseModel):
    pretest: Optional[bool] = None


@router.put("/better/settings")
def better_settings(body: BetterSettings) -> dict:
    from okuro.ai_models import better as B

    if body.pretest is None:
        return B.settings()
    return B.set_pretest(body.pretest)


class Decide(BaseModel):
    offer_id: str
    keep: str
    confirm: bool = False


@router.post("/better/decide")
def better_decide(body: Decide) -> dict:
    """Keep one engine; the other is removed (okuro-owned files only)."""
    from okuro.ai_models import better as B

    try:
        return B.decide(body.offer_id, body.keep, confirm=body.confirm)
    except PermissionError as exc:
        raise plain_error(428, "Couldn't apply this choice", exc, with_reason=True)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"no open offer {body.offer_id!r}")
    except ValueError as exc:
        raise plain_error(422, "Couldn't apply this choice", exc, with_reason=True)
    except RuntimeError as exc:
        raise plain_error(409, "Couldn't apply this choice", exc, with_reason=True)


class OfferRef(BaseModel):
    offer_id: str


@router.post("/better/later")
def better_later(body: OfferRef) -> dict:
    from okuro.ai_models import better as B

    try:
        return B.later(body.offer_id)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"no offer {body.offer_id!r}")


@router.get("/best-for")
def best_for(q: str) -> dict:
    """"What is best for logos?" — the engine okuro would use, why, and its
    measured speed here, plus the top two or three for Compare."""
    from okuro.ai_models import better as B

    return B.best_for(q)


def _known_ability(ability: str) -> None:
    from okuro.ai_models.abilities import ABILITIES

    if ability not in {a["id"] for a in ABILITIES}:
        raise HTTPException(status_code=404, detail=f"no ability {ability!r}")


@router.get("/{ability}/better")
def ability_better(ability: str) -> dict:
    from okuro.ai_models import better as B

    _known_ability(ability)
    return {"offer": B.offer_for(ability), "past_prompts": B.past_prompts(ability)}


class CompareBody(BaseModel):
    words: str
    engines: Optional[list[str]] = None


def _jobs_or_http(fn):
    from okuro.media import make

    try:
        return fn()
    except make.NotReady as exc:
        raise plain_error(409, "Couldn't start the comparison", exc, with_reason=True)
    except KeyError:
        raise HTTPException(status_code=404, detail="nothing to compare")
    except ValueError as exc:
        raise plain_error(422, "Couldn't start the comparison", exc, with_reason=True)


@router.post("/{ability}/better/compare", status_code=202)
def ability_better_compare(ability: str, body: CompareBody) -> dict:
    """Side by side: the same words on the current engine and the new one."""
    from okuro.ai_models import better as B

    _known_ability(ability)
    return _jobs_or_http(lambda: B.offer_compare(ability, body.words))


@router.post("/{ability}/compare", status_code=202)
def ability_compare(ability: str, body: CompareBody) -> dict:
    """Compare: the same words on the top two or three engines, or on every
    one of ``engines`` (no cap — owner decision d4d2e134 (2))."""
    from okuro.ai_models import better as B

    _known_ability(ability)

    def run():
        engines = body.engines or (B.best_for(body.words, ability=ability).get("compare")
                                   or [])[:3]
        return B.compare(ability, body.words, engines)

    return _jobs_or_http(run)


@router.get("/{ability}/setup")
def setup(ability: str) -> dict:
    """The set-up card's numbers for one ability: real download size (file
    listing, no download), free space, time from measured speed, whether it
    fits, and the removed engine "Add again" would bring back."""
    from okuro.ai_models.abilities import ABILITIES
    from okuro.ai_models.setup_offer import setup_offer

    if ability not in {a["id"] for a in ABILITIES}:
        raise HTTPException(status_code=404, detail=f"no ability {ability!r}")
    return setup_offer(ability)


class UnusedRemove(BaseModel):
    unit_id: str
    confirm: bool = False


@router.post("/unused/remove")
def remove_unused(body: UnusedRemove) -> dict:
    """Move one model with no known use (re-checked now) to the recycle bin —
    never deleted here. Never a file another tool uses; never without the
    user's yes (428)."""
    from okuro.ai_models.space_other import remove_unused as run

    try:
        return run(body.unit_id, confirm=body.confirm)
    except PermissionError as exc:
        raise plain_error(428, "Couldn't remove the unused models", exc, with_reason=True)
    except RuntimeError as exc:
        raise plain_error(409, "Couldn't remove the unused models", exc, with_reason=True)


@router.get("/recycle")
def recycle_list() -> dict:
    """What is in the recycle bin (still on the disk until emptied)."""
    from okuro.ai_models.recycle import KEEP_DAYS, entries

    items = [{k: e.get(k) for k in ("id", "name", "original_path", "unit_id", "gb",
                                    "moved_at", "expires_at")} for e in entries()]
    return {"items": items, "gb": round(sum(e["gb"] for e in items), 2), "keep_days": KEEP_DAYS}


@router.post("/recycle/{entry_id}/put-back")
def recycle_put_back(entry_id: str) -> dict:
    from okuro.ai_models.recycle import RecycleError, put_back

    try:
        return put_back(entry_id)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"nothing in the recycle bin as {entry_id!r}")
    except RecycleError as exc:
        raise plain_error(409, "Couldn't put it back", exc, with_reason=True)


class EmptyBin(BaseModel):
    confirm: bool = False
    ids: Optional[list[str]] = None


@router.post("/recycle/empty")
def recycle_empty(body: EmptyBin) -> dict:
    """Delete what is in the recycle bin for good (all, or ``ids``)."""
    from okuro.ai_models.recycle import empty

    try:
        return empty(confirm=body.confirm, ids=body.ids)
    except PermissionError as exc:
        raise plain_error(428, "Couldn't empty the recycle bin", exc, with_reason=True)


@router.get("/engines/{engine_id}/removal")
def removal(engine_id: str) -> dict:
    """What removing this engine deletes, keeps and frees. Changes nothing."""
    from okuro.ai_models.space import removal_plan

    try:
        return removal_plan(engine_id)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"no engine {engine_id!r}")


class Consent(BaseModel):
    confirm: bool = False


@router.post("/engines/{engine_id}/remove")
def remove(engine_id: str, body: Consent) -> dict:
    """Remove one engine (the user confirmed). It stays listed as "Can add again"."""
    from okuro.ai_models.space import remove_engine

    try:
        return remove_engine(engine_id, confirm=body.confirm)
    except PermissionError as exc:
        raise plain_error(428, "Couldn't remove this model", exc, with_reason=True)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"no engine {engine_id!r}")
    except RuntimeError as exc:
        raise plain_error(409, "Couldn't remove this model", exc, with_reason=True)


@router.post("/engines/{engine_id}/add-again")
def add_again(engine_id: str, body: Consent) -> dict:
    """Bring a removed engine back; a download needs ``confirm``."""
    from okuro.ai_models.space import add_again as run

    try:
        return run(engine_id, confirm=body.confirm)
    except PermissionError as exc:
        raise plain_error(428, "Couldn't bring this model back", exc, with_reason=True)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"no removed engine {engine_id!r}")
    except RuntimeError as exc:
        raise plain_error(409, "Couldn't bring this model back", exc, with_reason=True)


@router.get("/prompt-assistant")
def prompt_assistant_options() -> dict:
    """The text models that can write Make's prompts and the one registered."""
    from okuro.inference.prompt_assistant import options

    return options()


class PromptAssistantBody(BaseModel):
    #: the model to register; None = no local prompt assistant
    model: Optional[str] = None


@router.put("/prompt-assistant")
def prompt_assistant_register(body: PromptAssistantBody) -> dict:
    """Register the local prompt assistant; 409 for a model that cannot be one."""
    from okuro.inference.prompt_assistant import Refused, register

    try:
        return register(body.model)
    except Refused as exc:
        raise plain_error(409, "Couldn't register this model", exc, with_reason=True)


@router.get("/settings")
def get_settings() -> dict:
    from okuro.ai_models.space import settings

    return settings()


class SettingsBody(BaseModel):
    auto_remove: Optional[bool] = None


@router.put("/settings")
def put_settings(body: SettingsBody) -> dict:
    from okuro.ai_models.space import set_auto_remove, settings

    if body.auto_remove is None:
        return settings()
    return set_auto_remove(body.auto_remove)


@router.get("/first-run")
def first_run() -> dict:
    """The first-run screen: what this computer can do, sizes, times; nothing starts."""
    from okuro.ai_models.abilities import ability_map
    from okuro.ai_models.first_run import needed, plan, status

    return {**plan(), "needed": needed(ability_map()), "run": status()}


class FirstRunStart(BaseModel):
    choice: list[str]
    consent: bool = False


@router.post("/first-run/start")
def first_run_start(body: FirstRunStart) -> dict:
    from okuro.ai_models.first_run import start

    try:
        out = start(body.choice, consent=body.consent)
    except PermissionError as exc:
        raise plain_error(428, "Couldn't start the first set-up", exc, with_reason=True)
    except RuntimeError as exc:
        raise plain_error(409, "Couldn't start the first set-up", exc, with_reason=True)
    out.pop("_thread", None)
    return out


@router.get("/first-run/status")
def first_run_status() -> dict:
    from okuro.ai_models.first_run import status

    return status()


@router.post("/first-run/dismiss")
def first_run_dismiss() -> dict:
    from okuro.ai_models.first_run import dismiss

    return dismiss()
