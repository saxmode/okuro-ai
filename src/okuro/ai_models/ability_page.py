# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The ABILITIES tab in one read (wireframes 5.3 + 5.4): every ability
#          with its card lines (state, how fast, "Used by …"), what it is good
#          and weak at, the user's best results (``best_results``; ``best``
#          stays the map's Best engine id: no map key is shadowed), and — for the folded Details
#          only — its engines with Good at, Speed here, Size, Added, Last used and
#          what removing each one frees and costs. Plus the Space bar, the
#          ranked cleanup, the 90-day setting and whether first run is due.
# index:
#   GOOD_AT_WRITE / PRESET_PHRASE / TAGLINE
#   def engine_good_at / def ability_good_weak
#   def speed_text
#   def card_status
#   def best_results
#   def overview                          (+ each row's ``readiness``: ai_models.readiness)
# AGENT_HEADER_END -->
"""The Abilities page's data. Engine names travel ONLY inside ``details``.

Every line is derived from a record: states from the ability map, speeds from
engine tests and past results, "Used by" from the feature table in
``usage.FEATURES``, good/weak from what each engine is made for
(``prompting.specialized_for``) and from which curated picture styles offer its
family locally (``inference.comfy_presets``).
"""

from __future__ import annotations

import logging
from typing import Any, Optional

log = logging.getLogger("okuro.ai_models.ability_page")

#: text engine specialisation (ingest.specialization_from_name) -> words.
GOOD_AT_WRITE = {"general": "everyday writing", "code": "code", "reasoning": "reasoning",
                 "math": "maths", "sql": "database questions", "tool-use": "using tools",
                 "translation": "translation", "medical": "medical text",
                 "legal": "legal text", "vision": "pictures"}
#: curated picture style (comfy_presets.PRESETS id) -> words.
PRESET_PHRASE = {"photo": "photos", "illustration": "illustrations", "anime": "anime",
                 "logo": "logos", "cinematic": "film stills",
                 "poster": "exact text in pictures"}
#: The card's second line when nothing uses the ability yet.
TAGLINE = {"write": "Text, answers, code", "see": "Understand pictures and screenshots",
           "draw": "Pictures, illustrations, logos", "film": "Short video clips",
           "speak": "Try a voice", "listen": "Talk instead of typing",
           "compose": "Music and sound", "shape": "3D objects"}
_OTHER_GOOD = {"vlm": "pictures and screenshots", "video": "short clips",
               "stt": "speech to text", "tts": "reading aloud"}


# --- good at / weak at --------------------------------------------------------------

def _image_presets() -> list:
    try:
        from okuro.inference import comfy_presets as cp

        return [p for p in cp.list_presets("image")]
    except Exception:  # noqa: BLE001
        return []


def _local_families(preset) -> set[str]:
    from okuro.inference import comfy_presets as cp

    return {c.family.lower() for c in (preset.choices or []) if c.engine == cp.ENGINE_LOCAL}


def engine_good_at(engine: dict, *, presets: Optional[list] = None,
                   specialized: Optional[str] = None) -> list[str]:
    cap = engine.get("capability")
    if cap == "llm":
        return [GOOD_AT_WRITE.get(specialized or "general", specialized or "everyday writing")]
    if cap == "image":
        fam = (engine.get("family") or "").lower()
        presets = _image_presets() if presets is None else presets
        return [PRESET_PHRASE.get(p.id, p.label.lower()) for p in presets
                if fam and fam in _local_families(p)]
    return [_OTHER_GOOD[cap]] if cap in _OTHER_GOOD else []


def _unique(xs) -> list:
    out: list = []
    for x in xs:
        if x not in out:
            out.append(x)
    return out


def ability_good_weak(ability: dict, goods: dict[str, list[str]], *,
                      presets: Optional[list] = None) -> tuple[list[str], list[str]]:
    """Good at = what its ready engines are made for. Weak at = only where a
    record says so: a curated picture style no local engine can render."""
    ready = [e for e in ability["details"]["engines"] if e["status"] == "ready"]
    good = _unique(g for e in ready for g in goods.get(e["id"], []))
    weak: list[str] = []
    if ability["id"] == "draw" and ready:
        presets = _image_presets() if presets is None else presets
        weak = [PRESET_PHRASE.get(p.id, p.label.lower()) for p in presets
                if not _local_families(p)]
    return good, weak


# --- words for speed + state ------------------------------------------------------------

def _dur(seconds: float) -> str:
    if seconds < 90:
        return f"{seconds:.0f} s"
    return f"{round(seconds / 60)} min"


def speed_text(speed: Optional[dict]) -> Optional[str]:
    """"13 s", "106 tok/s", "1.5 s per second of speech" — measured only."""
    if not speed or not speed.get("value"):
        return None
    v = float(speed["value"])
    m = speed.get("metric")
    if m == "tokens_per_second":
        return f"{v:.0f} tok/s"
    if m == "seconds_per_picture":
        return f"{_dur(v)} per picture"
    if m == "seconds_per_clip":
        return f"{_dur(v)} per clip"
    if m == "seconds_per_piece":
        return f"{_dur(v)} per piece of music"
    if m == "seconds_per_object":
        return f"{_dur(v)} per 3D object"
    if m == "real_time_factor":
        return f"{v:.1f} s per second of sound"
    return None


def card_status(ability: dict, *, estimate_s: Optional[float] = None) -> str:
    """The card's first line: "Ready · Quick and Best", "Ready · 5 s per
    picture", "Getting ready · 40 %", "Add · 8 GB", "Not here"."""
    state = ability["state"]
    if state == "ready":
        aid = ability["id"]
        extra = None
        if aid in ("write", "see") and ability.get("quick") and ability["quick"] != ability.get("best"):
            extra = "Quick and Best"
        elif aid == "draw" and estimate_s:
            extra = f"{_dur(estimate_s)} per picture"
        elif aid == "film" and estimate_s:
            extra = f"{_dur(estimate_s)} per clip"
        elif aid == "compose" and estimate_s:
            extra = f"{_dur(estimate_s)} per piece"
        elif aid == "shape" and estimate_s:
            extra = f"{_dur(estimate_s)} per object"
        return f"Ready · {extra}" if extra else "Ready"
    if state == "getting_ready":
        p = ability.get("progress")
        return f"Getting ready · {round(p * 100)} %" if p is not None else "Getting ready"
    if state == "can_add":
        gb = ability.get("size_gb")
        if ability.get("source") == "again":
            return "Can add again" if not gb else f"Can add again · {gb:.0f} GB"
        if gb:
            return f"Add · {gb:.0f} GB"
        return "Add · no download"
    return ability.get("label") or "Not here"


# --- your best -------------------------------------------------------------------------

_KIND_FILTER = {"draw": "pictures", "film": "clips", "speak": "voice", "write": "text",
                "compose": "music", "shape": "3d"}


def follow_counts() -> dict:
    """Source result id -> how many results were made again or more from it.
    One scan of the asset store; it does not depend on the ability, so a page
    that shows several abilities asks it once (``best_results(follow=)``)."""
    from okuro.assets import store

    rows = store.get_db().fetchall(
        "SELECT json_extract(meta, '$.recipe.from_asset') AS src, COUNT(*) AS n "
        "FROM assets WHERE json_extract(meta, '$.recipe.from_asset') IS NOT NULL "
        "GROUP BY 1")
    return {r["src"]: int(r["n"]) for r in rows}


def best_results(ability: str, *, limit: int = 3, follow: Optional[dict] = None) -> dict:
    """The user's best results with this ability: items they made again or
    made more of (a follow-up names its source in ``recipe.from_asset``), most
    followed-up first. With none, the latest — labelled as such.

    ``follow`` = :func:`follow_counts` when the caller asks for several
    abilities in one read (the store is then scanned once, not once each)."""
    fid = _KIND_FILTER.get(ability)
    if not fid:
        return {"label": None, "items": []}
    try:
        from okuro.media import made

        items = [i for i in made.list_made(filter_id=fid, limit=200)
                 if (i.get("ability") or ability) == ability]
        if follow is None:
            follow = follow_counts()
    except Exception as exc:  # noqa: BLE001
        log.debug("best results unavailable: %s", exc)
        return {"label": None, "items": []}
    liked = sorted((i for i in items if follow.get(i["id"])),
                   key=lambda i: -follow[i["id"]])[:limit]
    if liked:
        return {"label": "Your best", "items": liked}
    return {"label": "Recently made", "items": items[:limit]}


# --- the one read ------------------------------------------------------------------------

def _file_names(engine_id: str) -> list[str]:
    from okuro.ai_models.bundle import bundles_root, load_bundle

    b = load_bundle(bundles_root() / engine_id)
    return [f.name for f in b.files] if b else []


def _specialized(engine_id: str) -> Optional[str]:
    from okuro.ai_models.bundle import bundles_root, load_bundle

    b = load_bundle(bundles_root() / engine_id)
    return ((b.prompting or {}).get("specialized_for") if b else None)


def overview(*, amap: Optional[dict] = None, with_best: bool = True) -> dict:
    # one read of the machine: each GPU question goes to the driver once
    from okuro.capability import probe_scope

    with probe_scope():
        return _overview(amap=amap, with_best=with_best)


def _overview(*, amap: Optional[dict], with_best: bool) -> dict:
    from okuro.ai_models import space as S
    from okuro.ai_models import usage as U
    from okuro.ai_models.first_run import needed

    if amap is None:
        from okuro.ai_models.abilities import ability_map

        amap = ability_map()
    engines = [e for a in amap["abilities"] for e in a["details"]["engines"]]
    for e in engines:
        if e.get("kind") == "bundle" and e.get("status") != "removed":
            e["file_names"] = _file_names(e["id"])
    last = U.last_used(engines)
    resolved = U.feature_engines()
    presets = _image_presets()
    plans: dict[str, dict] = {}
    # every engine's files walked ONCE for this read: the Space bar and each
    # engine's removal plan share it (a plan per engine used to re-walk every
    # other engine: N x N walks)
    index = S.file_index()

    def plan_of(eid: str) -> dict:
        if eid not in plans:
            plans[eid] = S.removal_plan(eid, index=index)
        return plans[eid]

    goods: dict[str, list[str]] = {}
    for e in engines:
        e.pop("file_names", None)
        spec = _specialized(e["id"]) if e.get("capability") == "llm" and e["kind"] == "bundle" else None
        goods[e["id"]] = engine_good_at(e, presets=presets, specialized=spec)
        e["good_at"] = goods[e["id"]]
        e["speed_text"] = speed_text(e.get("speed"))
        e["last_used"] = last.get(e["id"])
        users = U.used_by(e["id"], resolved)
        e["used_by"] = users
        e["uses_line"] = U.uses_line(users)
        e["in_use"] = e["id"] in (a.get("quick") for a in amap["abilities"]) or \
            e["id"] in (a.get("best") for a in amap["abilities"])
        e["removable"] = e.get("kind") == "bundle" and e.get("status") != "removed"
        if e["removable"]:
            try:
                p = plan_of(e["id"])
                e["frees_gb"] = p["frees_gb"]
                e["keeps_gb"] = round(sum(k["gb"] for k in p["keep"]), 2)
            except KeyError:
                e["removable"] = False
    try:
        from okuro.media import make

        estimates = {a["id"]: (make.estimate(a["id"], "quick", amap=amap) or {}).get("seconds")
                     for a in amap["abilities"] if a["state"] == "ready"}
    except Exception:  # noqa: BLE001
        estimates = {}
    try:
        from okuro.ai_models.better import page_offers

        offers = page_offers()
    except Exception as exc:  # noqa: BLE001 — no offer readable: none shown
        log.debug("can-get-better offers unavailable: %s", exc)
        offers = {}
    follow: Optional[dict] = None
    best_ok = with_best
    if with_best:
        try:
            follow = follow_counts()
        except Exception as exc:  # noqa: BLE001 — no store: no best results
            log.debug("best results unavailable: %s", exc)
            best_ok = False
    # ONE readiness truth (ai_models.readiness) — the object Make and Studio
    # read: a card that is not ready says it in the same words, with its fix
    try:
        from okuro.ai_models.readiness import for_rows

        ready = for_rows(amap["abilities"])
    except Exception as exc:  # noqa: BLE001 — no readiness: the card's own line
        log.debug("readiness unavailable: %s", exc)
        ready = {}
    abilities = []
    for a in amap["abilities"]:
        good, weak = ability_good_weak(a, goods, presets=presets)
        for e in a["details"]["engines"]:
            e["cost"] = S._cost_line(e, a) if e.get("removable") else None
        users = U.ability_users(a["id"], resolved)
        rd = ready.get(a["id"])
        abilities.append({
            **a,
            # Ready keeps its speed line; anything else says the readiness words
            "status_line": (rd["says"] if rd and rd["state"] != "ready"
                            else card_status(a, estimate_s=estimates.get(a["id"]))),
            "readiness": rd,
            "used_by": users,
            "used_by_line": f"Used by {', '.join(users)}" if users else None,
            "tagline": TAGLINE.get(a["id"]),
            "good_at": good, "weak_at": weak,
            # its own key: "best" is the map's Best engine id and stays it
            # (a page row never shadows a key of the map row it spreads)
            "best_results": ((best_results(a["id"], follow=follow) if best_ok
                              else {"label": None, "items": []}) if with_best else None),
            # "<Ability> can get better" (p6): only an engine that PASSED its
            # test here; one plain reason, no model name outside details
            "better": offers.get(a["id"]),
        })
    return {
        "schema": "okuro.abilities.page/v1",
        "generated_at": amap.get("generated_at"),
        "local": amap.get("local"),
        "abilities": abilities,
        "space": S.space_report(bundles=index.bundles, files_of=index.files_of),
        "cleanup": S.cleanup(amap, last_used=last,
                             used_by=lambda eid: U.used_by(eid, resolved), plans=plan_of),
        "settings": S.settings(),
        "first_run": needed(amap),
        "history_since": U.history_since(),
    }


__all__ = ["GOOD_AT_WRITE", "PRESET_PHRASE", "TAGLINE", "ability_good_weak", "best_results",
           "card_status", "engine_good_at", "overview", "speed_text"]
