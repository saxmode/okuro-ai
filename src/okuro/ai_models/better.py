# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: "<Ability> can get better" (flow 3) and "Which is best for X?"
#          (flow 5). Offers from the one judgement's T3 upgrades (judged in
#          ai_models/judgement.py, never here) for an ability the user uses; an optional quiet
#          pre-test (downloads default OFF); the offer on the card, once in the
#          morning brief; side by side on the user's own past prompts; keep one,
#          the other removed through the one remove path; a 14-day fade that
#          deletes a pre-test download; thumbs on results as a BOUNDED signal
#          for Auto; the "best for X" answer with its measured speed.
# index:
#   FADE_DAYS / THUMBS_WEIGHT / THUMBS_PRIOR / KNOWN_CANDIDATES
#   def load_state / save_state          (<bundles_root>/.can-get-better.json)
#   def settings / set_pretest           (pre-test downloads: default OFF)
#   def is_trial / trial_ids             (a pre-test engine is never a pick)
#   def scan                             (the judgement's T3 verdicts -> offers, waiting)
#   def pretest_tick                     (one quiet pre-test step; off by default)
#   def fade                             (14 days ignored -> faded, trial deleted)
#   def tick                             (daemon entry: scan + pretest + fade)
#   def page_offers / offer_for          (what the card / detail show)
#   def mark_briefed / brief_lines       (the morning brief, once)
#   def past_prompts                     ("Try three of your own past prompts")
#   def compare                          (same words on Make's line: 2+ engines, no
#                                         cap (d4d2e134) OR 2-3 Recipe versions of
#                                         one model, R5)
#   def decide                           (keep one; the other is removed)
#   def pick_in_compare / compare_pick_of (model shelf M3: the owner's pick inside
#                                         one compare group — a win; COMPARE_PICKS,
#                                         one per group, members as made._member)
#   def later                            ("Later")
#   def rate / comment / thumbs / thumbs_factor (thumbs up/down, bounded;
#                                         a free-text comment per result, R5)
#   def best_for                         (pick, reason, measured speed, compare set;
#                                         model shelf M2: never a model benched for
#                                         the Module — def _benched; a model named
#                                         by hand still runs in compare)
# AGENT_HEADER_END -->
"""Can get better — new engines, earned on this computer, kept by the user.

**Counted** (U1) — decided by the ONE judgement (``judgement.upgrade_verdicts``,
trigger T3), not here. A candidate counts only when ALL hold —

* its ability is one the user USES: a feature runs on it (Chat, Morning brief,
  …) or one of its engines has a real use in the last ``USED_DAYS`` days;
* it FITS this computer: the placement space has a
  full-speed placement when idle — never an offload;
* it HELPS: it is a newer version of an engine that ability runs today, of the
  SAME KIND (``lineage.relate`` step 0) — or a registered known candidate
  whose gain is stated (Film: TI2V-5B adds "start from a picture");
* it is not already one of this computer's engines.

**Offered** (U2): only after it PASSED okuro's own test here. The quiet
pre-test (download + test) runs only when the setting is on — DEFAULT OFF,
because a real download needs the user's yes — and only when the disk keeps
``PRETEST_KEEP_FREE_GB`` free after it. A pre-test engine is marked ``trial``:
it is never Quick, Best, Auto or a chat alias until the user keeps it.

**Words.** Everything user-facing here is ability words; model names travel
only in ``details`` for the folded Details drawer.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from okuro.ai_models import judgement as _J

log = logging.getLogger("okuro.ai_models.better")

STATE_FILE = ".can-get-better.json"
FADE_DAYS = 14
USED_DAYS = _J.USED_DAYS
#: Free space a pre-test download must leave on the disk it lands on (GB).
PRETEST_KEEP_FREE_GB = 50.0
#: Downloads that did not become an engine before an offer is given up.
PRETEST_ATTEMPTS = 3
#: Quiet hours: no pre-test starts here (the nightly GPU window).
QUIET_HOURS = ((3, 30), (6, 30))

#: Thumbs as a BOUNDED signal on measured data (U6):
#:   t = (up - down) / (up + down + THUMBS_PRIOR)       in (-1, 1)
#:   effective_seconds = measured_seconds * (1 - THUMBS_WEIGHT * t)
#: so thumbs move an engine's measured time by at most +-15 %. They reorder
#: only engines a rule already admitted (passed, fits, answers visibly):
#: a failed / never-fitting / thinking-only engine is never in that pool, so it
#: can never win through thumbs.
THUMBS_WEIGHT = 0.15
THUMBS_PRIOR = 3

_ABILITY_NAME = {"write": "Write", "see": "See", "draw": "Draw", "film": "Film",
                 "speak": "Speak", "listen": "Listen", "compose": "Compose", "shape": "Shape"}
_CAP_ABILITY = {"llm": "write", "vlm": "see", "image": "draw", "video": "film",
                "tts": "speak", "stt": "listen", "music": "compose", "3d": "shape"}

#: The registered upgrades are T3's seed rows and live with the judgement
#: (judgement.KNOWN_UPGRADES); the name is kept for callers of this module.
KNOWN_CANDIDATES: tuple[dict, ...] = _J.KNOWN_UPGRADES


# --- state ------------------------------------------------------------------------

def _root(root: Optional[Path] = None) -> Path:
    if root is not None:
        return Path(root)
    from okuro.ai_models.bundle import bundles_root

    return bundles_root()


def _state_root(root: Optional[Path] = None) -> Path:
    """Where the offers file lives: ``root`` when given (tests), else
    ``OKURO_BETTER_STATE`` (a proof run that must not touch the live state),
    else beside the engines."""
    if root is not None:
        return Path(root)
    import os

    env = os.environ.get("OKURO_BETTER_STATE")
    return Path(env) if env else _root(None)


def load_state(root: Optional[Path] = None) -> dict:
    try:
        data = json.loads((_state_root(root) / STATE_FILE).read_text())
    except (OSError, ValueError):
        data = {}
    data.setdefault("offers", {})
    data.setdefault("settings", {})
    return data


def save_state(data: dict, root: Optional[Path] = None) -> None:
    base = _state_root(root)
    base.mkdir(parents=True, exist_ok=True)
    tmp = base / (STATE_FILE + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True))
    tmp.replace(base / STATE_FILE)


def _iso(ts: Optional[float] = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() if ts is None else ts))


def _ts(iso: Optional[str]) -> Optional[float]:
    if not iso:
        return None
    try:
        import calendar

        return float(calendar.timegm(time.strptime(iso, "%Y-%m-%dT%H:%M:%SZ")))
    except (ValueError, TypeError):
        return None


def settings(root: Optional[Path] = None) -> dict:
    s = load_state(root).get("settings") or {}
    return {"pretest": bool(s.get("pretest", False)),
            "pretest_text": "Let okuro download and test a newer engine quietly "
                            "when there is space. Nothing changes until you pick it."}


def set_pretest(on: bool, root: Optional[Path] = None) -> dict:
    data = load_state(root)
    data["settings"]["pretest"] = bool(on)
    save_state(data, root)
    return settings(root)


# --- trial engines ------------------------------------------------------------------

def is_trial(bundle: Any) -> bool:
    """A pre-test engine the user has not kept: never a pick, never an alias."""
    src = getattr(bundle, "source", None) if not isinstance(bundle, dict) else bundle.get("source")
    return bool((src or {}).get("trial"))


def trial_ids(bundles: Iterable[Any]) -> set[str]:
    return {b.id for b in bundles if is_trial(b)}


# --- offers from the one judgement's T3 verdicts ---------------------------------

def _discovery_rows() -> list[dict]:
    try:
        from okuro.ai_models.discoveries import list_discoveries

        return [r for r in list_discoveries(limit=200, variants="show")
                if r.get("status") in ("new", "acknowledged")]
    except Exception as exc:  # noqa: BLE001
        log.debug("discoveries unavailable: %s", exc)
        return []


def scan(*, root: Optional[Path] = None, amap: Optional[dict] = None,
         discoveries: Optional[list[dict]] = None,
         known: Iterable[dict] = KNOWN_CANDIDATES,
         used_fn: Optional[Callable[[str], tuple[bool, str]]] = None,
         fit_fn: Optional[Callable[[dict], tuple[bool, str, dict]]] = None,
         size_fn: Optional[Callable[[dict], Optional[float]]] = None,
         relate_fn: Optional[Callable] = None,
         now: Optional[float] = None) -> dict:
    """T3 verdicts -> offers. Returns ``{counted, skipped, offers}``.

    This module does NOT judge: :func:`okuro.ai_models.judgement.upgrade_verdicts`
    decides (ability ready · used · helps · full speed here), and this keeps
    the offer state. A counted verdict becomes an offer in state ``waiting``
    (needs its test); offers already decided / faded / failed are never
    re-opened for the same candidate. Every verdict that is not an offer is
    kept in ``skipped`` with its reason.
    """
    now = time.time() if now is None else now
    if amap is None:
        from okuro.ai_models.abilities import ability_map

        amap = ability_map()
    data = load_state(root)
    offers = data["offers"]
    cands = _J.upgrade_candidates(
        _discovery_rows() if discoveries is None else discoveries, known=known)
    verdicts = _J.upgrade_verdicts(
        cands, amap=amap, used_fn=used_fn, fit_fn=fit_fn,
        size_fn=size_fn or _remote_size, relate_fn=relate_fn, root=root,
        require_used=True, now=now)
    counted, skipped = [], []
    for v in verdicts:
        c = v["cand"]
        verdict = {"id": c["id"], "ability": c["ability"], "name": c.get("name")}
        if not v["offer"]:
            skipped.append({**verdict, "why": v["why"]})
            continue
        prev = offers.get(c["id"])
        if prev and prev.get("state") in ("decided", "faded", "failed"):
            skipped.append({**verdict, "why": f"already {prev['state']}"})
            continue
        offer = prev or {"id": c["id"], "found_at": _iso(now), "state": "waiting"}
        offer.update({
            "ability": c["ability"], "ref": c.get("ref"), "file": c.get("file"),
            "files": c.get("files"), "reuse": c.get("reuse"),
            "engine_id": c.get("engine_id"), "family": c.get("family"),
            "name": c.get("name"), "size_gb": c.get("size_gb"),
            "reason": v["reason"], "why": {"used": v["used"], "helps": v["helps"],
                                          "fits": v["fits"]},
            "replaces": v["replaces"], "known": bool(c.get("known")),
            "adds": c.get("adds") or [],
        })
        offers[c["id"]] = offer
        counted.append(offer)
    save_state(data, root)
    return {"counted": counted, "skipped": skipped, "offers": offers}


def _remote_size(c: dict) -> Optional[float]:
    if c.get("files") and all(f.get("bytes") for f in c["files"]):
        return round(sum(int(f["bytes"]) for f in c["files"]) / 1024 ** 3, 1)
    if c.get("file"):
        from huggingface_hub import HfApi

        from .source_http import hf_identity

        info = HfApi(**hf_identity("model-source")).get_paths_info(c["ref"], [c["file"]])
        size = sum(int(getattr(p, "size", 0) or 0) for p in info)
        return round(size / 1024 ** 3, 1) if size else None
    from okuro.ai_models.setup_offer import remote_size_gb

    return remote_size_gb(c["ref"])


# --- the quiet pre-test (U2) ------------------------------------------------------

def _quiet_now(now: float) -> bool:
    lt = time.localtime(now)
    m = lt.tm_hour * 60 + lt.tm_min
    (h1, m1), (h2, m2) = QUIET_HOURS
    return h1 * 60 + m1 <= m < h2 * 60 + m2


def _passed(bundle, ability: str) -> tuple[Optional[bool], Optional[str]]:
    """``(passed, why)`` from the engine's own test stamp; None = not decided yet.

    Write / See must also answer VISIBLY (time-to-visible probe) and without
    leaked self-talk in the visible answer (``visible.self_talk``)."""
    from okuro.ai_models.bundle import activation_state_of

    q = bundle.qualification or {}
    state = activation_state_of(q)
    if state == "failed":
        return False, q.get("error") or "did not pass its test here"
    if state != "activated":
        return None, None
    if ability in ("write", "see"):
        v = q.get("visible") or {}
        if "visible_ok" not in v:
            return None, None
        from okuro.ai_models.write_choice import answers_visibly

        if v.get("self_talk"):
            return False, "its answer showed its own thinking"
        if not answers_visibly({"visible": v}):
            return False, "no readable answer in time"
    return True, None


def pretest_tick(*, root: Optional[Path] = None, now: Optional[float] = None,
                 pull_fn: Optional[Callable[..., dict]] = None,
                 free_fn: Optional[Callable[[], Optional[float]]] = None,
                 load_fn: Optional[Callable[[str], Any]] = None,
                 remove_fn: Optional[Callable[..., dict]] = None,
                 qualify_fn: Optional[Callable[[str, Path], Any]] = None) -> dict:
    """One quiet pre-test step. Nothing is downloaded unless ``pretest`` is on.

    1. offers in ``testing``: read their engine's test stamp — passed ->
       ``offered`` (visible to the user); failed -> ``failed`` and the pre-test
       download is removed.
    2. with the setting on, outside quiet hours and with room on the disk, the
       oldest ``waiting`` offer is downloaded as a TRIAL engine and queued for
       its test (the pull queues it).
    """
    now = time.time() if now is None else now
    base = _root(root)
    _require_store(base, root)
    data = load_state(root)
    if load_fn is None:
        from okuro.ai_models.bundle import load_bundle

        def load_fn(bid: str):
            return load_bundle(base / bid)
    out: dict = {"checked": [], "started": None, "why": None}
    for o in data["offers"].values():
        if o.get("state") != "testing" or not o.get("engine"):
            continue
        b = load_fn(o["engine"])
        if b is None:
            o["state"], o["error"] = "failed", "the test download is gone"
            continue
        passed, why = _passed(b, o["ability"])
        if passed is None:
            continue
        if passed:
            from okuro.ai_models.abilities import engine_speed

            o["state"], o["offered_at"] = "offered", _iso(now)
            o["speed"] = engine_speed(b.capability, b.qualification)
        else:
            o["state"], o["error"] = "failed", why
            _remove_trial(o, root=base, remove_fn=remove_fn)
        out["checked"].append({"id": o["id"], "state": o["state"]})

    if not settings(root)["pretest"]:
        out["why"] = "pre-test downloads are off"
    elif _quiet_now(now):
        out["why"] = "quiet hours"
    elif any(o.get("state") == "testing" for o in data["offers"].values()):
        out["why"] = "one pre-test at a time"
    else:
        waiting = sorted((o for o in data["offers"].values() if o.get("state") == "waiting"),
                         key=lambda o: o.get("found_at") or "")
        if not waiting:
            out["why"] = "nothing waiting"
        else:
            o = waiting[0]
            if free_fn is None:
                from okuro.ai_models.space import free_gb as free_fn
            free = free_fn()
            need = float(o.get("size_gb") or 0)
            if free is None:
                # Could not look — not the same answer as "no room".
                out["why"] = "free disk space could not be read"
            elif not need or free - need * 1.15 < PRETEST_KEEP_FREE_GB:
                out["why"] = (f"not enough space: {free} GB free, needs {need} GB and "
                              f"{PRETEST_KEEP_FREE_GB:.0f} GB left over")
            else:
                if pull_fn is None:
                    from okuro.ai_models.acquire import pull_model as pull_fn
                if o.get("files"):
                    res = pull_engine(o, pull_fn=pull_fn, root=base)
                else:
                    res = pull_fn(o["ref"], file=o.get("file"))
                bid = ((res or {}).get("bundle") or {}).get("id")
                if not bid:
                    # A download that did not become an engine: tried again on
                    # a later day, given up after PRETEST_ATTEMPTS.
                    o["error"] = (res or {}).get("error") or \
                        ((res or {}).get("bundle") or {}).get("reason") or "download failed"
                    o["attempts"] = int(o.get("attempts") or 0) + 1
                    if o["attempts"] >= PRETEST_ATTEMPTS:
                        o["state"] = "failed"
                else:
                    _mark_trial(bid, o, base, load_fn)
                    o.update({"state": "testing", "engine": bid, "pulled_at": _iso(now)})
                    if o.get("files"):
                        # Tested NOW, by this code, through the broker — not left
                        # to the activation queue (a daemon on older code could
                        # otherwise fail a family it does not know yet).
                        (qualify_fn or _qualify)(bid, base)
                out["started"] = o["id"]
    save_state(data, root)
    if out["why"] == "free disk space could not be read":
        from okuro.system.job_status import JobSkipped

        raise JobSkipped("pre-test download not started: free disk space could not be read")
    return out


def _require_store(base: Path, root: Optional[Path]) -> None:
    """Skip the run when the engine store is not there (unmounted disk).

    Without this, every ``testing`` offer read its engine as gone and was
    failed for good ("the test download is gone"), and the offers file was
    written onto the empty mount point. A store that was never created where
    nothing configured one (the default place, a freshly chosen model store's
    okuro folder) is a fresh install — nothing to do, not a skip.
    """
    if base.is_dir():
        return
    from okuro.ai_models.bundle import missing_root_reason

    if root is None and missing_root_reason(base) is None:
        return
    from okuro.system.job_status import JobSkipped

    raise JobSkipped(f"engine store not reachable: {base} (unmounted?) — no offer touched")


def _sha256(path: Path) -> str:
    import hashlib

    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 24), b""):
            h.update(chunk)
    return h.hexdigest()


def _find_local(want: dict, base: Path) -> Optional[Path]:
    """A byte-identical copy of ``want`` already on this computer: a file of
    another engine with the same name and size whose sha256 matches."""
    from okuro.ai_models.bundle import scan_bundles

    for b in scan_bundles(base):
        for f in b.files:
            if Path(f.name).name != want["name"] or int(f.size_bytes or 0) != int(want["bytes"]):
                continue
            real = Path(os.path.realpath(b.path / "files" / f.name))
            if real.is_file() and (not want.get("sha256") or _sha256(real) == want["sha256"]):
                return real
    return None


def pull_engine(o: dict, *, pull_fn: Callable[..., dict], root: Path,
                find_fn: Optional[Callable[[dict, Path], Optional[Path]]] = None,
                sha_fn: Callable[[Path], str] = None) -> dict:
    """Download a multi-file engine through okuro's pull path (each file lands
    in the model store and is registered), check each file's size and sha256,
    link any shared part already here, and assemble ONE engine from them.

    Returns ``{"bundle": {"id"}}`` or ``{"error"}`` — the shape of a pull."""
    from okuro.ai_models.acquire import AcquisitionError, materialize_bundle
    from okuro.ai_models.bundle import Bundle

    sha_fn = sha_fn or _sha256
    link: dict[str, Path] = {}
    dest = None
    for f in o["files"]:
        r = pull_fn(o["ref"], file=f["file"]) or {}
        d = (r.get("destination") or {}).get("path")
        if not d or r.get("state") not in ("installed", "downloaded"):
            return {"error": r.get("reason") or f"download of {f['file']} failed"}
        path = Path(d) / f["file"]
        if not path.is_file():
            return {"error": f"{f['file']} is not where the pull put it"}
        if f.get("bytes") and path.stat().st_size != int(f["bytes"]):
            return {"error": f"{f['file']}: {path.stat().st_size} bytes, expected {f['bytes']}"}
        if f.get("sha256") and sha_fn(path) != f["sha256"]:
            return {"error": f"{f['file']}: checksum does not match the source"}
        link[f["file"]] = path
        dest = dest or {"store": (r.get("destination") or {}).get("store"), "path": d}
    for want in o.get("reuse") or []:
        here = (find_fn or _find_local)(want, root)
        if here is None:
            return {"error": f"{want['name']} is not on this computer (it would need a download)"}
        link[want.get("as") or want["name"]] = here
    b = Bundle(id=o.get("engine_id") or f"{_CAP_OF.get(o['ability'], 'video')}.{o['id'].split(':')[-1]}",
               capability=_CAP_OF.get(o["ability"], "video"), path=root / "x",
               display_name=o.get("name") or o["id"], format="safetensors",
               source={"catalog_id": f"huggingface:{o['ref']}", "source": "huggingface",
                       "store": dest["store"], "store_path": dest["path"],
                       "files": [f["file"] for f in o["files"]]})
    try:
        b = materialize_bundle(b, link=link, root=root, queue=False)
    except AcquisitionError as exc:
        return {"error": str(exc)}
    return {"ok": True, "bundle": {"ok": True, "id": b.id}}


_CAP_OF = {"write": "llm", "see": "vlm", "draw": "image", "film": "video",
           "compose": "music", "shape": "3d"}


def _qualify(bundle_id: str, base: Path) -> dict:
    """The engine's own test, now (background priority, through the broker)."""
    from okuro.inference.activation import activate_bundle

    return activate_bundle(bundle_id, root=base)


def _mark_trial(bundle_id: str, offer: dict, base: Path, load_fn) -> None:
    from okuro.ai_models.bundle import write_bundle

    b = load_fn(bundle_id)
    if b is None:
        return
    b.source = {**(b.source or {}), "trial": {"offer": offer["id"], "since": _iso()}}
    write_bundle(b, root=base)
    try:
        from okuro.bridge.local_models import invalidate

        invalidate()
    except Exception:  # noqa: BLE001
        pass


def _remove_trial(offer: dict, *, root: Path, remove_fn=None) -> Optional[dict]:
    """Delete a pre-test download through the one remove path; no tombstone
    (a rejected trial is not an engine the user had)."""
    eid = offer.get("engine")
    if not eid:
        return None
    from okuro.ai_models import space as S

    remove_fn = remove_fn or S.remove_engine
    try:
        res = remove_fn(eid, confirm=True, root=root, reason="pretest")
    except KeyError:
        return None
    except Exception as exc:  # noqa: BLE001 — kept, and said so
        log.warning("pre-test engine %s not removed: %s", eid, exc)
        offer["remove_error"] = str(exc)
        return None
    S.forget_removed(eid, root)
    offer["removed"] = {"engine": eid, "frees_gb": (res or {}).get("frees_gb")}
    return res


# --- the 14-day fade (U5) ----------------------------------------------------------

def fade(*, root: Optional[Path] = None, now: Optional[float] = None,
         remove_fn: Optional[Callable[..., dict]] = None) -> list[str]:
    """Offers ignored for ``FADE_DAYS`` days fade; a pre-test download of a
    faded offer is deleted. Ignored = no side-by-side tried since it was
    offered ("Later" is ignoring it). Returns the faded offer ids."""
    now = time.time() if now is None else now
    data = load_state(root)
    base = _root(root)
    faded = []
    for o in data["offers"].values():
        if o.get("state") not in ("offered", "waiting", "testing"):
            continue
        since = _ts(o.get("tried_at")) or _ts(o.get("offered_at")) or _ts(o.get("found_at"))
        if since is None or now - since < FADE_DAYS * 86400:
            continue
        o["state"], o["faded_at"] = "faded", _iso(now)
        _remove_trial(o, root=base, remove_fn=remove_fn)
        faded.append(o["id"])
    save_state(data, root)
    return faded


def tick(*, root: Optional[Path] = None) -> dict:
    """Daemon entry (daily): fade first, then one pre-test step."""
    out = {"faded": fade(root=root)}
    out["pretest"] = pretest_tick(root=root)
    return out


# --- what the page shows (U3, B1, B3) -----------------------------------------------

def _speed_text(speed: Optional[dict]) -> Optional[str]:
    from okuro.ai_models.ability_page import speed_text

    return speed_text(speed)


def offer_for(ability: str, *, root: Optional[Path] = None,
              data: Optional[dict] = None) -> Optional[dict]:
    """The one offered upgrade for ``ability`` (card + detail), or None.

    Only a PASSED engine is ever returned (state ``offered``)."""
    data = data or load_state(root)
    live = [o for o in data["offers"].values()
            if o.get("ability") == ability and o.get("state") == "offered"]
    if not live:
        return None
    o = sorted(live, key=lambda x: x.get("offered_at") or "")[0]
    # The engine's CURRENT test is the truth, not the snapshot taken when the
    # offer opened: a re-test (new graph, new size) changes what the card says,
    # and a re-test that failed withdraws the offer.
    cur = _current_speed(o, root)
    if cur is False:
        return None
    if cur:
        o = {**o, "speed": cur}
    speed = _speed_text(o.get("speed"))
    gb = o.get("size_gb")
    text = o.get("reason") or ""
    if gb:
        text += f" {gb:.0f} GB."
    if speed:
        text += f" Tested fine on this computer: {speed}."
    frees = None
    if o.get("replaces"):
        try:
            from okuro.ai_models.space import removal_plan

            frees = removal_plan(o["replaces"], root=root)["frees_gb"]
        except Exception:  # noqa: BLE001
            frees = None
    return {"id": o["id"], "ability": ability, "reason": o.get("reason"), "text": text.strip(),
            "size_gb": gb, "speed": o.get("speed"), "speed_text": speed,
            "later": bool(o.get("later_at")), "frees_gb": frees,
            "details": {"new": o.get("engine"), "current": o.get("replaces"),
                        "name": o.get("name")}}


def _current_speed(o: dict, root: Optional[Path]):
    """The offered engine's speed from its test stamp now; False when that
    test no longer passes; None when there is no engine to read."""
    if not o.get("engine"):
        return None
    try:
        from okuro.ai_models.abilities import engine_speed
        from okuro.ai_models.bundle import load_bundle

        b = load_bundle(_root(root) / o["engine"])
    except Exception:  # noqa: BLE001
        return None
    if b is None:
        return False
    passed, _why = _passed(b, o["ability"])
    if passed is False:
        return False
    return engine_speed(b.capability, b.qualification) if passed else None


def page_offers(*, root: Optional[Path] = None) -> dict[str, dict]:
    data = load_state(root)
    out = {}
    for ab in _ABILITY_NAME:
        o = offer_for(ab, root=root, data=data)
        if o:
            out[ab] = o
    return out


def brief_lines(*, root: Optional[Path] = None) -> list[dict]:
    """Offers the morning brief has not mentioned yet — each is said ONCE."""
    data = load_state(root)
    out = []
    for o in data["offers"].values():
        if o.get("state") == "offered" and not o.get("briefed_at"):
            out.append({"id": o["id"],
                        "text": f"{_ABILITY_NAME[o['ability']]} can get better: "
                                f"{o.get('reason') or ''}".strip()})
    return out


def mark_briefed(ids: Iterable[str], *, root: Optional[Path] = None) -> None:
    data = load_state(root)
    for i in ids:
        if i in data["offers"]:
            data["offers"][i]["briefed_at"] = _iso()
    save_state(data, root)


def later(offer_id: str, *, root: Optional[Path] = None) -> dict:
    data = load_state(root)
    o = data["offers"].get(offer_id)
    if not o:
        raise KeyError(offer_id)
    o["later_at"] = _iso()
    save_state(data, root)
    return {"ok": True, "id": offer_id}


# --- side by side (U4) -----------------------------------------------------------

def past_prompts(ability: str, *, limit: int = 3, db: Any = None) -> list[str]:
    """The user's own words from past Make results of this ability, newest
    first, each once."""
    try:
        from okuro.db import get_db

        db = db or get_db()
        rows = db.fetchall(
            "SELECT json_extract(meta, '$.recipe.words') AS w FROM assets "
            "WHERE json_extract(meta, '$.recipe.ability') = ? "
            "AND json_extract(meta, '$.recipe.words') IS NOT NULL "
            "AND COALESCE(json_extract(meta, '$.recipe.mode'), 'new') != 'compare' "
            "ORDER BY created_at DESC LIMIT 60", (ability,))
    except Exception as exc:  # noqa: BLE001
        log.debug("past prompts unavailable: %s", exc)
        return []
    out: list[str] = []
    for r in rows:
        w = (r["w"] or "").strip()
        if w and w not in out:
            out.append(w)
        if len(out) >= limit:
            break
    return out


def compare(ability: str, words: str, engines: Optional[list[str]] = None, *,
            labels: Optional[list[str]] = None, queue=None, offer_id: Optional[str] = None,
            root: Optional[Path] = None,
            recipe_versions: Optional[list] = None, seed: Optional[int] = None,
            quality: str = "quick", settings: Optional[dict] = None,
            group: Optional[str] = None) -> dict:
    """Same words, one after another on Make's line, side by side. Each
    result lands in Made with its recipe (mode ``compare``, the group in
    ``settings.compare``) and its measured time.

    ONE implementation, two keys (give exactly one):

    * ``engines`` — two or more engines of the ability (today's Compare / side
      by side; no upper limit, owner decision d4d2e134 (2));
    * ``recipe_versions`` — ``[(recipe_id, version), …]``: 2-3 versions of ONE
      model's Recipe (R5). Every version runs on the same words, the same input
      files (``settings``: every port of the Module by its name — the start
      picture, a mask, a reference picture …) and the SAME seed (``seed``, else
      one is drawn here), pinned to that version — live is never changed. Only
      the owner/orchestrator path calls this with versions.

    ``group`` lets several calls (one per prompt row) share one batch id."""
    from okuro.media import make

    if (engines is None) == (recipe_versions is None):
        raise ValueError("compare takes engines or recipe_versions, not both")
    q = queue or make.QUEUE
    group = group or f"cmp-{int(time.time() * 1000)}"
    base = {**(settings or {}), "compare": group}
    jobs = []
    if recipe_versions is not None:
        from okuro.ai_models import recipes as R

        pins = [(str(r[0]), int(r[1])) for r in recipe_versions]
        if not 2 <= len(pins) <= 3:
            raise ValueError("compare runs two or three Recipe versions")
        if len({rid for rid, _ in pins}) != 1:
            raise ValueError("Recipe versions to compare belong to ONE model's Recipe")
        if len({v for _, v in pins}) != len(pins):
            raise ValueError("each Recipe version is compared once")
        recs = [R.resolve_pin({"id": rid, "version": v}, module=ability) for rid, v in pins]
        if seed is None:
            seed = int.from_bytes(os.urandom(4), "big")
        for i, rec in enumerate(recs):
            job = q.submit(ability=ability, words=words, quality=quality, engine=rec["model_ref"],
                           mode="compare", settings=dict(base), seed=seed,
                           recipe_pin={"id": rec["id"], "version": rec["version"]})
            jobs.append({"slot": (labels[i] if labels else f"version {rec['version']}"),
                         "engine": rec["model_ref"], "recipe_id": rec["id"],
                         "version": rec["version"], "status": rec["status"],
                         "job_id": job.id})
        return {"group": group, "words": words, "ability": ability, "seed": seed,
                "image": base.get("image"), "jobs": jobs}
    # no upper limit (owner decision d4d2e134 (2)): the caller asks first,
    # with the count and the time, like a Prompt Set run's always-ask
    if len(engines) < 2:
        raise ValueError("compare runs two or more engines")
    for i, eid in enumerate(engines):
        job = q.submit(ability=ability, words=words, engine=eid, mode="compare",
                       settings=dict(base), seed=seed)
        jobs.append({"slot": (labels[i] if labels else f"engine {i + 1}"),
                     "engine": eid, "job_id": job.id})
    if offer_id:
        data = load_state(root)
        o = data["offers"].get(offer_id)
        if o:
            o["tried_at"] = _iso()
            o["tries"] = int(o.get("tries") or 0) + 1
            save_state(data, root)
    return {"group": group, "words": words, "ability": ability, "jobs": jobs}


def offer_compare(ability: str, words: str, *, root: Optional[Path] = None, queue=None) -> dict:
    """Side by side for the offered upgrade: current (left) vs new (right)."""
    o = offer_for(ability, root=root)
    if not o or not o["details"]["current"] or not o["details"]["new"]:
        raise KeyError(ability)
    return compare(ability, words, [o["details"]["current"], o["details"]["new"]],
                   labels=["current", "new"], queue=queue, offer_id=o["id"], root=root)


def decide(offer_id: str, keep: str, *, confirm: bool = False, root: Optional[Path] = None,
           remove_fn: Optional[Callable[..., dict]] = None) -> dict:
    """Keep one engine; the other is removed through the ONE remove path
    (``space.remove_engine``: okuro-owned files only, adopted files shared with
    other tools are never deleted). ``confirm`` is the user's click."""
    if keep not in ("current", "new"):
        raise ValueError("keep is 'current' or 'new'")
    if not confirm:
        raise PermissionError("keeping one engine removes the other; that needs the user's yes")
    from okuro.ai_models import space as S

    base = _root(root)
    data = load_state(base)
    o = data["offers"].get(offer_id)
    if not o or o.get("state") != "offered":
        raise KeyError(offer_id)
    new, current = o.get("engine"), o.get("replaces")
    loser = current if keep == "new" else new
    remove_fn = remove_fn or S.remove_engine
    res = remove_fn(loser, confirm=True, root=base, reason="replaced")
    if keep == "new":
        from okuro.ai_models.bundle import load_bundle, write_bundle

        b = load_bundle(base / new)
        if b is not None:
            src = dict(b.source or {})
            src.pop("trial", None)
            b.source = src
            write_bundle(b, root=base)
    else:
        S.forget_removed(new, base)   # a rejected trial was never the user's engine
    try:
        from okuro.bridge.local_models import invalidate

        invalidate()
    except Exception:  # noqa: BLE001
        pass
    o.update({"state": "decided", "decided": {"keep": keep, "at": _iso(), "removed": loser,
                                             "frees_gb": (res or {}).get("frees_gb")}})
    save_state(data, base)
    return {"ok": True, "keep": keep, "removed": loser, "frees_gb": (res or {}).get("frees_gb")}


# --- thumbs (U6) -----------------------------------------------------------------

def rate(asset_id: str, value: int) -> dict:
    """Thumbs up (1), down (-1) or cleared (0) on one Made result."""
    if value not in (-1, 0, 1):
        raise ValueError("value is 1, -1 or 0")
    from okuro.assets import store

    a = store.get_asset(asset_id)
    if not a:
        raise KeyError(asset_id)
    store.update_meta(asset_id, {"rating": value or None, "rated_at": _iso() if value else None})
    return {"ok": True, "id": asset_id, "rating": value or None}


#: Model shelf M3: the owner's picks OF this result, one per compare group —
#: ``meta.compare_picks`` = [{group, at}]. A result can be a member of several
#: groups (the original of "Try other models" joins each try it starts,
#: ``made.COMPARE_IN``), so it can hold several picks.
COMPARE_PICKS = "compare_picks"


def pick_in_compare(group: str, asset_id: Optional[str], *, db: Any = None) -> dict:
    """The owner's pick inside ONE compare group (a make of several models):
    this result is the one he prefers — a win for its model (model shelf M3,
    owner decision d4d2e134 (3): the nudge counts these; never a score). A
    member is what Made shows in the group (``made._member``: made in it, or
    joined it like the original of "Try other models"). One pick per group:
    picking another moves it; ``asset_id`` None clears it. Lives on the asset
    beside the rating, one entry per group (:data:`COMPARE_PICKS`), so a pick
    in one group never touches the result's pick in another. Returns
    ``{group, picked, at}``. Raises ``KeyError`` (no such result) and
    ``ValueError`` (the result is not in that group)."""
    from okuro.assets import store
    from okuro.media.made import _member

    db = db or store.get_db()
    group = str(group or "")
    if asset_id is not None:
        a = store.get_asset(asset_id, db=db)
        if not a:
            # inside an isolation, normal okuro's result is read there, never picked there
            store.refuse_if_normal([asset_id], db)
            raise KeyError(asset_id)
        if _member(a.get("meta") or {}, group) is None:
            raise ValueError("only a result of this compare can be its pick")
    at = _iso()
    # json edits in SQL, not a read-modify-write of meta: a thumb given to the
    # same result in between is never lost; both statements in one transaction
    with db.transaction():
        db.execute(
            "UPDATE assets SET meta = json_set(meta, '$.compare_picks', "
            "(SELECT json_group_array(json(j.value)) "
            "FROM json_each(assets.meta, '$.compare_picks') j "
            "WHERE json_extract(j.value, '$.group') IS NOT ?)) "
            "WHERE EXISTS (SELECT 1 FROM json_each(assets.meta, '$.compare_picks') j "
            "WHERE json_extract(j.value, '$.group') = ?)", (group, group))
        if asset_id is not None:
            db.execute(
                "UPDATE assets SET meta = json_set(COALESCE(meta, '{}'), '$.compare_picks', "
                "json_insert(COALESCE(json_extract(meta, '$.compare_picks'), json('[]')), "
                "'$[#]', json(?))) WHERE id = ?",
                (json.dumps({"group": group, "at": at}), str(asset_id)))
    return {"group": group, "picked": asset_id, "at": at if asset_id else None}


def compare_pick_of(group: str, *, db: Any = None) -> dict:
    """``{group, picked, at}`` — the owner's pick in this compare group (the
    result whose :data:`COMPARE_PICKS` names it), or ``picked`` None."""
    from okuro.assets import store

    db = db or store.get_db()
    g = str(group or "")
    r = db.fetchone("SELECT a.id, json_extract(j.value, '$.at') AS at FROM assets a, "
                    "json_each(a.meta, '$.compare_picks') j "
                    "WHERE json_extract(j.value, '$.group') = ? ORDER BY at DESC LIMIT 1", (g,))
    return {"group": g, "picked": r["id"] if r else None, "at": r["at"] if r else None}


#: A comment is a short note, not a document.
COMMENT_MAX = 2000


def comment(asset_id: str, text: Optional[str]) -> dict:
    """A free-text verdict on one Made result (R5): what is wrong or right
    with it, in the owner's words. Empty clears it. Lives on the asset
    (``meta.comment``) beside the rating, so a Recipe's verdicts are a query
    (``recipes.verdicts``), never a copy."""
    from okuro.assets import store

    a = store.get_asset(asset_id)
    if not a:
        raise KeyError(asset_id)
    t = (text or "").strip()
    if len(t) > COMMENT_MAX:
        raise ValueError(f"a comment is at most {COMMENT_MAX} characters")
    store.update_meta(asset_id, {"comment": t or None, "commented_at": _iso() if t else None})
    return {"ok": True, "id": asset_id, "comment": t or None}


def thumbs(*, db: Any = None) -> dict[str, dict]:
    """engine id -> {"up", "down"} from rated Made results (recipe.engine)."""
    try:
        from okuro.db import get_db

        db = db or get_db()
        rows = db.fetchall(
            "SELECT json_extract(meta, '$.recipe.engine') AS e, "
            "json_extract(meta, '$.rating') AS r, COUNT(*) AS n FROM assets "
            "WHERE json_extract(meta, '$.rating') IN (1, -1) "
            "AND json_extract(meta, '$.recipe.engine') IS NOT NULL GROUP BY 1, 2")
    except Exception as exc:  # noqa: BLE001
        log.debug("thumbs unavailable: %s", exc)
        return {}
    out: dict[str, dict] = {}
    for r in rows:
        t = out.setdefault(r["e"], {"up": 0, "down": 0})
        t["up" if int(r["r"]) > 0 else "down"] += int(r["n"])
    return out


def thumbs_factor(t: Optional[dict]) -> float:
    """``1 - THUMBS_WEIGHT * (up - down) / (up + down + THUMBS_PRIOR)`` — a
    multiplier on MEASURED seconds, always within [0.85, 1.15]."""
    if not t:
        return 1.0
    up, down = int(t.get("up") or 0), int(t.get("down") or 0)
    score = (up - down) / (up + down + THUMBS_PRIOR)
    return 1.0 - THUMBS_WEIGHT * score


# --- which is best for X (U6) -----------------------------------------------------

#: Words in a question -> (ability, what the engine should be made for).
_TOPICS: tuple[tuple[str, str, Optional[str]], ...] = (
    (r"\blogos?\b|\bicons?\b|\billustrat|\bdrawings?\b|\bcartoon|\bposters?\b", "draw",
     "illustrations"),
    (r"\bphotos?\b|\bportraits?\b|\bproduct shots?\b|\brealistic\b", "draw", "photos"),
    (r"\banime\b|\bmanga\b", "draw", "anime"),
    (r"\bpictures?\b|\bimages?\b|\bart\b", "draw", None),
    (r"\bvideos?\b|\bclips?\b|\bfilms?\b|\banimations?\b", "film", None),
    (r"\bread(ing)? aloud\b|\bvoices?\b|\bnarrat|\bspeak|\bpodcasts?\b", "speak", None),
    (r"\bmusic\b|\bsongs?\b|\bmelod", "compose", None),
    (r"\b3d\b|\bmesh(es)?\b", "shape", None),
    (r"\bscreenshots?\b|\bdescribe (a |the )?(picture|image|photo)", "see", None),
    (r"\bcode\b|\bcoding\b|\bprogram|\bscripts?\b|\bpython\b|\bsql\b", "write", "code"),
    (r"\bmaths?\b|\breasoning\b|\blogic\b|\bpuzzles?\b", "write", "reasoning"),
)


def topic_of(question: str) -> tuple[str, Optional[str], str]:
    """``(ability, made_for, topic)`` for "What is best for logos?"."""
    q = (question or "").strip().lower()
    m = re.search(r"best (?:engine |model |one )?(?:for|at|to)\s+(.+?)[?.!]*$", q)
    topic = (m.group(1) if m else q).strip()
    for pat, ab, made_for in _TOPICS:
        if re.search(pat, topic):
            return ab, made_for, topic
    return "write", "everyday writing" if topic else None, topic


def _seconds(speed: Optional[dict]) -> Optional[float]:
    if not speed or speed.get("basis") != "test" or not speed.get("value"):
        return None
    v = float(speed["value"])
    return 200.0 / v if speed.get("metric") == "tokens_per_second" else v


def _benched(module: str) -> set[str]:
    """The engines the owner benched for this Module (model shelf, per
    Module — owner decision 1c3348c3). Never raises: nothing benched."""
    from okuro.ai_models.model_shelf import benched_ids

    return benched_ids(module)


def best_for(question: str, *, ability: Optional[str] = None, amap: Optional[dict] = None,
             thumbs_by_engine: Optional[dict] = None, presets: Optional[list] = None,
             specialized: Optional[Callable[[str], Optional[str]]] = None,
             benched: Optional[Iterable[str]] = None) -> dict:
    """The engine okuro would use for X, why, and its measured speed here.

    Evidence, in this order: what the engine is MADE FOR (its family's curated
    styles / its specialisation), okuro's TEST on this computer (measured
    seconds; Write/See: time to the first readable answer), and the user's
    THUMBS on past results (bounded, :func:`thumbs_factor`). Only engines that
    passed and can run here are ranked — never a failed, never-fitting or
    thinking-only one. ``compare`` = the top two or three, for "Compare".

    Model shelf M2: never an engine the owner BENCHED for this Module — read
    from the model shelf's store (``benched`` given: that set instead) and
    from the map's own ``benched`` mark; a benched engine is still run when
    named by hand (:func:`compare` takes it). Every Ready engine benched:
    no engine, and the answer says so (``make.BENCHED_TEXT``).
    """
    from okuro.ai_models.ability_page import engine_good_at

    guessed, made_for, topic = topic_of(question)
    if ability and ability != guessed:
        made_for = None          # the words were about another ability
    ability = ability or guessed
    if amap is None:
        from okuro.ai_models.abilities import ability_map

        amap = ability_map()
    row = next((a for a in amap.get("abilities") or [] if a["id"] == ability), None)
    name = _ABILITY_NAME[ability]
    base = {"ability": ability, "ability_name": name, "topic": topic, "made_for": made_for}
    if row is None or row.get("state") != "ready":
        return {**base, "engine": None, "compare": [],
                "answer": f"{name} is not set up on this computer yet.",
                "state": (row or {}).get("state")}
    eligible = set((row.get("details") or {}).get("eligible") or [])
    off = set(benched) if benched is not None else _benched(ability)
    ready = [e for e in row["details"]["engines"]
             if e.get("status") == "ready" and not e.get("trial")
             and (not eligible or e["id"] in eligible)]
    pool = [e for e in ready if not e.get("benched") and e["id"] not in off]
    if ready and not pool:
        from okuro.media.make import BENCHED_TEXT

        return {**base, "engine": None, "compare": [], "answer": BENCHED_TEXT}
    tb = thumbs() if thumbs_by_engine is None else thumbs_by_engine

    def spec(eid: str) -> Optional[str]:
        if specialized is not None:
            return specialized(eid)
        try:
            from okuro.ai_models.ability_page import _specialized

            return _specialized(eid)
        except Exception:  # noqa: BLE001
            return None

    scored = []
    for e in pool:
        good = engine_good_at(e, presets=presets,
                              specialized=spec(e["id"]) if e.get("capability") == "llm" else None)
        secs = _seconds(e.get("speed"))
        if ability in ("write", "see") and (e.get("visible") or {}).get("ttv_s") is not None:
            v = e["visible"]
            secs = float(v.get("cold_start_s") or 0) + float(v.get("ttv_cold_s") or v["ttv_s"])
        t = tb.get(e["id"])
        eff = secs * thumbs_factor(t) if secs is not None else None
        match = bool(made_for and made_for in good)
        scored.append({"engine": e, "good_at": good, "seconds": secs, "effective": eff,
                       "match": match, "thumbs": t or {"up": 0, "down": 0}})
    if not scored:
        return {**base, "engine": None, "compare": [],
                "answer": f"{name} has no engine that passed its test here."}
    # Quick's own pick breaks ties when nothing was measured.
    scored.sort(key=lambda s: (0 if s["match"] else 1,
                               s["effective"] if s["effective"] is not None else float("inf"),
                               0 if s["engine"]["id"] == row.get("quick") else 1,
                               s["engine"]["id"]))
    top = scored[0]
    e = top["engine"]
    speed = _speed_text(e.get("speed"))
    if ability in ("write", "see") and top["seconds"] is not None:
        speed = f"first words after about {top['seconds']:.0f} s, starting from cold"
    why: list[str] = []
    if top["match"]:
        why.append(f"it is made for {made_for}")
    elif top["good_at"]:
        why.append(f"it is made for {', '.join(top['good_at'])}")
    if top["seconds"] is not None:
        why.append("it was the fastest in okuro's test on this computer"
                   if all(s["seconds"] is None or s["seconds"] >= top["seconds"]
                          for s in scored if s["match"] == top["match"])
                   else "okuro tested it on this computer")
    up = top["thumbs"]["up"]
    if up:
        why.append(f"you liked {up} of its results")
    label = f"{name}'s engine for {made_for}" if top["match"] else f"{name}'s engine"
    answer = f"For {topic or 'this'}, okuro would use {label}"
    answer += f" — {', '.join(why)}." if why else "."
    if speed:
        answer += f" Measured speed here: {speed}."
    return {**base, "engine": e["id"], "label": label, "reason": ", ".join(why) or None,
            "speed_text": speed, "answer": answer,
            "compare": [s["engine"]["id"] for s in scored[:3]] if len(scored) > 1 else [],
            "details": [{"engine": s["engine"]["id"], "name": s["engine"].get("name"),
                         "good_at": s["good_at"], "seconds": s["seconds"],
                         "effective_seconds": (round(s["effective"], 2)
                                               if s["effective"] is not None else None),
                         "thumbs": s["thumbs"]} for s in scored]}


__all__ = ["FADE_DAYS", "KNOWN_CANDIDATES", "THUMBS_PRIOR", "THUMBS_WEIGHT", "USED_DAYS",
           "best_for", "brief_lines", "comment", "compare", "decide", "fade",
           "is_trial", "later", "load_state", "mark_briefed",
           "offer_compare", "offer_for", "page_offers", "past_prompts", "pretest_tick",
           "COMPARE_PICKS", "compare_pick_of", "pick_in_compare",
           "rate", "scan", "set_pretest", "settings", "thumbs",
           "thumbs_factor", "tick", "topic_of", "trial_ids"]
