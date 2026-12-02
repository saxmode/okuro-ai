# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: MADE — one library for everything okuro made, of every kind, read
#          from the single asset store. Filters in the user's words (Pictures,
#          Clips, Voice, Music, Text, 3D), search over names and words, and per
#          item what it is, which ability made it, how long it is, when and how
#          fast it was made, and whether its recipe is kept (Make again).
#          Before reading, it indexes result folders the store did not know
#          yet — okuro's own and the shared ComfyUI output folders — IN PLACE:
#          files are never moved, copied or deleted.
# index:
#   FILTERS / MEDIA            (MEDIA: Studio's library kinds — what an item IS on a
#                               wire, a mask / depth map by the Module that made it)
#   def media_counts / def day_runs
#                              (Studio's Library: a count per kind; the view cut by
#                               the viewer's day in list order — S4)
#   def comfy_output_dirs      (own + governed ComfyUI output, indexed read-only)
#   def sync_sources           (studio + deliveries + ComfyUI outputs, throttled)
#   MADE_AT_SQL / def views / def merged (a view's stores: inside an isolation its
#                               own AND normal okuro's, read through — media/
#                               made_scope; merged newest first, paging stable)
#   def list_made / def items_of / def get_made / def counts / def count
#                              (each item's `folder_id`; a folder / "none" /
#                               one model's Tries narrow them — made_folders;
#                               items_of = given ids in order: made_runs' pages)
#   def item                   (one store row -> one Made item; its tweak links;
#                               the user's words + what the model got, P2; the
#                               ways of its one "Change" entry — Change it / Edit this;
#                               model chips: `pick` {model, name, rule, says} from
#                               meta.run.pick, `compare` {group, index, total};
#                               model shelf M2: `model` {id, name, cloud} = def _model
#                               -> make.model_named, the ONE reader of who made it)
#   def tweak_group            (levers W1-runs: an original + every same-seed tweak
#                               of it, oldest first — the Before · After group)
#   def set_links / set_groups / set_group
#                              (Prompt Sets P5: the Made GROUP of a run said yes
#                               to — which run rows a result fills, read from
#                               prompt_set_rows.asset_id and never from
#                               meta.run.set; one summary per run for its card;
#                               one run's results in row order for its grid;
#                               read in the running scope's store — an
#                               isolation keeps its own runs)
#   def compare_group / picks  (model chips: one make of several models as Made shows
#                               it — linked by meta.run.compare.group, index order;
#                               the picks of a run's rows)
#   def model_words_of         (what each result's model got, read against the
#                               person's words — Make's running-jobs items)
#   COMPARE_IN / def join_compare (model shelf M2: an EXISTING item joins a compare it
#                               was not made in — the original of "Try other models"
#                               as index 0, an identical repeat served from Made;
#                               meta.compare_in [{group, index, total}], one atomic
#                               append; compare_group reads both links)
# AGENT_HEADER_END -->
"""Made: every result, one list, each with what it needs to be made again."""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from pathlib import Path
from subprocess import SubprocessError
from typing import Any, Optional

log = logging.getLogger("okuro.media.made")

#: filter id -> (label, SQL condition over ``assets a``). Icons are the icon
#: library, not things made, so no filter includes them.
# COALESCE: a row without a recipe gives NULL, and NOT NULL would drop it
# from Voice as well as from Music.
_MUSIC = ("(COALESCE(json_extract(a.meta, '$.recipe.ability'), '') = 'compose' OR "
          "a.id IN (SELECT asset_id FROM asset_tags WHERE tag = 'music'))")
#: Results OTHER tools made through a ComfyUI okuro governs (and extra folders
#: an operator adds). Everything else in the store okuro made.
OTHER_FOLDERS = ("(COALESCE(a.folder, '') = 'comfyui-governed' "
                 "OR COALESCE(a.folder, '') LIKE 'extra-%')")
#: Test renders (engine checks, smoke runs) never show — tagged at index time.
TEST_TAG = "test-render"
from okuro.assets.store import DERIVED_TAG  # noqa: E402 — the store's own marker
#: A file saved under this prefix is a test render (the qualifiers use it).
TEST_RENDER_PREFIX = "okuro_test"
_NOT_TEST = f"a.id NOT IN (SELECT asset_id FROM asset_tags WHERE tag = '{TEST_TAG}')"
#: Files dropped on Make (a picture to look at, a recording to write down)
#: are inputs, not things okuro made (p7).
_NOT_INPUT = "COALESCE(a.folder, '') != 'make-input'"
#: What okuro made for its OWN use (D10 = B, owner 2026-11-08: a reading's
#: transcript or frame — assets/store DERIVED_TAG, set as it is stored) is not
#: the user's work: no Made listing, count, run or rating shows it; its
#: source shows it (:func:`derived_of`).
_NOT_DERIVED = ("a.id NOT IN (SELECT asset_id FROM asset_tags WHERE tag = "
                f"'{DERIVED_TAG}')")
# Keep the source row: output-directory scans dedupe on its path, and existing
# Studio/chat references still own their asset. Deletion is from the Made library.
NOT_DELETED = "json_extract(a.meta, '$.made_deleted_at') IS NULL"
_MADE = (f"a.kind IN ('image','illustration','video','audio','text','3d') AND {_NOT_INPUT} "
         f"AND {_NOT_DERIVED} AND {NOT_DELETED}")
_OKURO = f"{_MADE} AND NOT {OTHER_FOLDERS}"
FILTERS: dict[str, tuple[str, str]] = {
    "all": ("All", _OKURO),
    "pictures": ("Pictures", f"{_OKURO} AND a.kind IN ('image','illustration')"),
    "clips": ("Clips", f"{_OKURO} AND a.kind = 'video'"),
    "voice": ("Voice", f"{_OKURO} AND a.kind = 'audio' AND NOT {_MUSIC}"),
    "music": ("Music", f"{_OKURO} AND a.kind = 'audio' AND {_MUSIC}"),
    "text": ("Text", f"{_OKURO} AND a.kind = 'text'"),
    "3d": ("3D", f"{_OKURO} AND a.kind = '3d'"),
    "other": ("From other tools", f"{_MADE} AND {OTHER_FOLDERS}"),
}

_PICTURE = "a.kind IN ('image','illustration')"
#: STUDIO'S LIBRARY KINDS (Studio S4, 2026-11-22): a Made item by what it IS on a
#: Studio wire — the media words of media/file_media and lib/studio-graph — on top
#: of any filter. A mask or a depth map is a picture a Module MADE as one (its
#: `picture_kind`), never one whose pixels happen to be two-tone (review a33c82d6:
#: a line drawing is not a mask — that is a port's fit, media/file_media).
MEDIA: dict[str, str] = {
    "image": _PICTURE,
    "video": "a.kind = 'video'",
    "audio": "a.kind = 'audio'",
    "text": "a.kind = 'text'",
    "3d": "a.kind = '3d'",
    "mask": f"{_PICTURE} AND json_extract(a.meta, '$.picture_kind') = 'mask'",
    "depth": f"{_PICTURE} AND json_extract(a.meta, '$.picture_kind') = 'depth'",
}

#: kind -> the item noun ("fox clip") and the ability that makes it.
_NOUN = {"image": "picture", "illustration": "picture", "video": "clip",
         "audio": "voice", "text": "text", "3d": "3D object"}
_ABILITY_OF_KIND = {"image": "draw", "illustration": "draw", "video": "film",
                    "audio": "speak", "text": "write", "3d": "shape"}
ABILITY_NAMES = {"write": "Write", "see": "See", "draw": "Draw", "film": "Film",
                 "speak": "Speak", "listen": "Listen", "compose": "Compose",
                 "shape": "Shape"}

_SYNC_EVERY_S = 60.0
_last_sync = 0.0
_sync_lock = threading.Lock()


def _container_output(container: str) -> Optional[Path]:
    """Host folder a ComfyUI container writes its results to (its bind mount
    on ``/app/ComfyUI/output`` or any ``.../output``), read from Docker."""
    import subprocess

    try:
        out = subprocess.run(
            ["docker", "inspect", "--format", "{{json .Mounts}}", container],
            capture_output=True, text=True, timeout=5, check=False)
        mounts = json.loads(out.stdout or "null") or []
    except Exception as exc:  # noqa: BLE001 — no docker: nothing to add
        log.debug("made: docker inspect %s failed: %s", container, exc)
        return None
    for m in mounts:
        dest = str(m.get("Destination") or "").rstrip("/")
        if dest.endswith("/output") and m.get("Source"):
            return Path(m["Source"])
    return None


_DIRS_CACHE: dict[str, Any] = {}


def comfy_output_dirs() -> list[tuple[str, Path]]:
    """(folder label, path) of the ComfyUI output folders okuro indexes.

    okuro's own install's output folder, and the output folder of the ComfyUI
    okuro governs (``conventions.comfyui.governed.container``), found through
    Docker rather than written down. ``OKURO_MADE_EXTRA_DIRS``
    (``os.pathsep``-separated) adds more.
    """
    from okuro.db.engine import okuro_home

    dirs = [("comfyui-own", okuro_home() / "comfyui" / "output")]
    now = time.monotonic()
    if now - _DIRS_CACHE.get("at", -1e9) > 600:
        found = None
        try:
            from okuro.inference.gpu_governor import governed_comfyui

            gov = governed_comfyui() or {}
            if gov.get("container"):
                found = _container_output(str(gov["container"]))
        except Exception as exc:  # noqa: BLE001
            log.debug("made: governed ComfyUI unknown: %s", exc)
        _DIRS_CACHE.update(at=now, governed=found)
    if _DIRS_CACHE.get("governed"):
        dirs.append(("comfyui-governed", _DIRS_CACHE["governed"]))
    for extra in (os.environ.get("OKURO_MADE_EXTRA_DIRS") or "").split(os.pathsep):
        if extra.strip():
            p = Path(extra.strip()).expanduser()
            dirs.append((f"extra-{p.name}", p))
    return dirs


_COPY_CACHE: dict[tuple[str, int], bool] = {}


def _sha256(path: Path) -> Optional[str]:
    import hashlib

    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
    except OSError:
        return None
    return h.hexdigest()


def _is_copy(f: Path, by_size: dict[int, list[Path]], hashes: dict[str, Optional[str]]) -> bool:
    """True when ``f`` is byte-identical to a file the store already indexes.

    okuro's own ComfyUI keeps a copy of every result it renders in its output
    folder, and okuro fetches the same bytes into its results folder — so
    without this every Make result would appear twice in Made. Size first,
    hash only on a size match; the answer is cached per (path, mtime).
    """
    st = f.stat()
    key = (str(f), st.st_mtime_ns)
    if key in _COPY_CACHE:
        return _COPY_CACHE[key]
    same = by_size.get(st.st_size) or []
    copy = False
    if same:
        mine = _sha256(f)
        for other in same:
            k = str(other)
            if k not in hashes:
                hashes[k] = _sha256(other)
            if mine and hashes[k] == mine:
                copy = True
                break
    _COPY_CACHE[key] = copy
    return copy


def is_test_render(name: str) -> bool:
    """A file an engine check or a smoke run wrote, by its name."""
    low = name.lower()
    return low.startswith(TEST_RENDER_PREFIX) or "_smoke" in low


def sync_comfy_outputs(*, dirs: Optional[list[tuple[str, Path]]] = None, db: Any = None) -> int:
    """Index every media file in the ComfyUI output folders not yet known.

    Read-only on disk: rows reference the files where they are (``abs_path``);
    nothing is moved, copied or deleted, and a vanished file is left alone. A
    file that is a byte-identical copy of an indexed result is skipped, and so
    is everything under the isolated subfolder (okuro.extensions.isolation.
    COMFY_SUBFOLDER: isolated work's files, never okuro.db's). Never inside an
    isolated scope.
    """
    from okuro.assets import store
    from okuro.extensions.isolation import COMFY_SUBFOLDER, outputs_elsewhere

    if outputs_elsewhere():
        return 0
    db = db or store.get_db()
    rows = db.fetchall("SELECT abs_path, rel_path, byte_size FROM assets")
    known = {r["abs_path"] for r in rows if r["abs_path"]}
    by_size: dict[int, list[Path]] = {}
    for r in rows:
        if not r["byte_size"]:
            continue
        p = store.resolve_file(dict(r))
        if p is not None:
            by_size.setdefault(int(r["byte_size"]), []).append(p)
    hashes: dict[str, Optional[str]] = {}
    n = 0
    for label, d in (dirs if dirs is not None else comfy_output_dirs()):
        if not d.is_dir():
            continue
        for f in sorted(d.rglob("*")):
            if not f.is_file() or COMFY_SUBFOLDER in f.relative_to(d).parts:
                continue
            km = store._KIND_BY_EXT.get(f.suffix.lower())
            if not km or str(f.resolve()) in known:
                continue
            try:
                if _is_copy(f, by_size, hashes):
                    continue
                mtime = time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                      time.gmtime(f.stat().st_mtime))
                tags = ["comfyui"] + ([TEST_TAG] if is_test_render(f.name) else [])
                row = store.register_asset(kind=km[0], source="import", folder=label, path=f,
                                           mime=km[1], title=_title_from_file(f),
                                           meta={"file_mtime": mtime}, tags=tags, db=db)
                by_size.setdefault(int(row.get("byte_size") or 0), []).append(f)
                n += 1
            except Exception as exc:  # noqa: BLE001
                log.warning("made: skip %s: %s", f, exc)
    return n


_bg: dict[str, Any] = {"thread": None}


def _sync_comfy_bg() -> None:
    try:
        n = sync_comfy_outputs()
        if n:
            log.info("made: indexed %d ComfyUI result file(s) in place", n)
    except Exception as exc:  # noqa: BLE001
        log.warning("made: ComfyUI output sync failed: %s", exc)


def sync_sources(*, force: bool = False, background: bool = True) -> None:
    """Heal the store from every folder results land in (at most once a minute).

    The studio and delivery folders are small and synced inline. ComfyUI
    output folders can hold thousands of files, so they are indexed on a
    background thread (one at a time) and a first large index never blocks
    the page.
    """
    global _last_sync
    from okuro.extensions.isolation import outputs_elsewhere

    if outputs_elsewhere():
        return      # isolated work (okuro.extensions.isolation): okuro's folders are not its own
    with _sync_lock:
        if not force and time.monotonic() - _last_sync < _SYNC_EVERY_S:
            return
        _last_sync = time.monotonic()
    from okuro.assets import store

    for fn in (store.sync_studio_dir, store.sync_deliveries_dir):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 — one bad folder never blanks Made
            log.warning("made: %s failed: %s", getattr(fn, "__name__", fn), exc)
    if not background:
        _sync_comfy_bg()
        return
    with _sync_lock:
        t = _bg["thread"]
        if t is not None and t.is_alive():
            return
        t = threading.Thread(target=_sync_comfy_bg, name="made-index", daemon=True)
        _bg["thread"] = t
    t.start()


def _title_from_file(f: Path) -> str:
    stem = re.sub(r"_\d{4,}_?$", "", f.stem)
    return re.sub(r"[_\-]+", " ", stem).strip() or f.stem


_ARTICLES = {"a", "an", "the"}


def _title_words(text: Optional[str]) -> list[str]:
    """Words of a source title. Dates, counters and hashes are not words
    ("morning-brief-09f5123d4632" -> morning, brief)."""
    return [w for w in re.findall(r"[A-Za-zÀ-ÿ0-9'’]+", text or "")
            if not w.isdigit() and not re.fullmatch(r"[0-9a-f]{6,}", w.lower())]


def short_name(text: Optional[str], noun: str) -> str:
    """A few words that say what the item is: "red fox running clip"."""
    words = _title_words(text)
    while words and words[0].lower() in _ARTICLES:
        words = words[1:]
    head = " ".join(words[:3]).lower()
    if not head:
        return noun
    return head if head.endswith(noun) else f"{head} {noun}"


_NAME_MAX = 60


def _clip(text: str) -> str:
    if len(text) <= _NAME_MAX:
        return text
    return text[:_NAME_MAX].rsplit(" ", 1)[0].rstrip(",;:.") + "…"


_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _is_series(title: Optional[str]) -> bool:
    """A title okuro generates again and again: its counters, dates or hashes
    are what tell one from the next ("morning-brief-2026-09-26")."""
    tokens = re.findall(r"[A-Za-zÀ-ÿ0-9'’]+", title or "")
    return any(t.isdigit() or re.fullmatch(r"[0-9a-f]{6,}", t.lower()) for t in tokens)


def _day(title: Optional[str], made_at: Optional[str]) -> Optional[str]:
    """"26 Sep" — the date in the title when it carries one, else when it was made."""
    m = re.search(r"(20\d{2})-(\d{2})-(\d{2})", title or "") or \
        re.search(r"(20\d{2})-(\d{2})-(\d{2})", str(made_at or ""))
    if not m:
        return None
    month = int(m.group(2))
    if not 1 <= month <= 12:
        return None
    return f"{int(m.group(3))} {_MONTHS[month - 1]}"


def display_name(words: Optional[str], title: Optional[str], noun: str,
                 made_at: Optional[str] = None) -> str:
    """What the item is called in Made.

    The words it was made from, when kept; else its source title, cleaned
    ("morning-brief-09f5…" -> "morning brief"); only with neither, the noun.
    An item with no words whose title is one of a repeated series gets its
    day, so the series can be told apart: "Morning brief · 26 Sep"
    (decided 2026-09-27).
    """
    w = " ".join((words or "").split())
    if w:
        return _clip(w)
    t = " ".join(_title_words(title))
    if not t:
        return noun
    if made_at is not None and _is_series(title):
        day = _day(title, made_at)
        if day:
            return f"{_clip(t[:1].upper() + t[1:])} · {day}"
    return _clip(t)


def _kind_of(row: dict) -> str:
    if row["kind"] in ("image", "illustration"):
        return "picture"
    if row["kind"] == "video":
        return "clip"
    if row["kind"] == "audio":
        meta = row.get("meta") or {}
        if (meta.get("recipe") or {}).get("ability") == "compose" or "music" in (row.get("tags") or []):
            return "music"
        return "voice"
    return {"text": "text", "3d": "3d"}.get(row["kind"], row["kind"])


def _duration(row: dict) -> Optional[float]:
    meta = row.get("meta") or {}
    recipe = meta.get("recipe") or {}
    s = recipe.get("settings") or {}
    if s.get("duration_s"):
        return float(s["duration_s"])
    if row["kind"] == "video" and s.get("frames") and s.get("fps"):
        return round((int(s["frames"]) - 1) / float(s["fps"]), 1)
    if meta.get("duration"):
        try:
            return float(meta["duration"])
        except (TypeError, ValueError):
            return None
    return None


def _module_label(module_id: Optional[str]) -> Optional[str]:
    """The label of a data-only Module (R7) from the ``modules`` table — the
    seed names above stay as they are."""
    if not module_id:
        return None
    try:
        from okuro.ai_models import recipes as R

        m = R.get_module(module_id)
        return m["label"] if m else None
    except Exception:  # noqa: BLE001
        return None


def _isolated() -> bool:
    from okuro.extensions.isolation import active

    return active()


def _generation_comments(meta: dict) -> list[dict]:
    """Prompt adaptations as generation details; never the owner's verdict comment."""
    run = meta.get("run") or {}
    prompt = run.get("prompt") or {}
    review = ((run.get("driver") or {}).get("pre") or {}).get("fidelity") or {}
    out = []
    seen = set()

    def add(stage, text):
        if isinstance(text, str) and text.strip() and (stage, text.strip()) not in seen:
            seen.add((stage, text.strip()))
            out.append({"stage": stage, "text": text.strip()})

    add("translation", prompt.get("notice"))
    if isinstance(review, dict):
        for field in ("changes", "issues"):
            for text in review.get(field) or []:
                add("review", text)
        if not any(x["stage"] == "review" for x in out):
            add("review", review.get("comment"))
    return out


#: What a Made item read through from normal okuro inside an isolation says of
#: itself (media/made_scope): where it lives, that it is not changed here — no
#: thumb, note or judge (each a write the store refuses: read_only_normal).
_READ_ONLY = {"from_scope": "normal", "read_only": True, "can_rate": False}


def name_of(row: dict, *, has_recipe: Optional[bool] = None) -> str:
    """What a store row is called in Made — THE one reader of an item's name:
    :func:`item` shows it on the tile, and the search (:func:`_where`) matches
    it, so a name a tile shows always finds its tile (todo 253e5a26: "Podcast ·
    7 Jul" found nothing — the search read the raw title, the tile a cleaned
    title with its day). ``has_recipe`` when the caller already knows it."""
    meta = row.get("meta") or {}
    recipe = meta.get("recipe") or {}
    noun = "music" if _kind_of(row) == "music" else _NOUN.get(row["kind"], "item")
    if has_recipe is None:
        from okuro.media.make import user_words_of

        has_recipe = bool(user_words_of(row) and recipe.get("ability"))
    made_at = recipe.get("made_at") or meta.get("file_mtime") or row.get("created_at")
    return display_name(recipe.get("words") or meta.get("prompt"), row.get("title"), noun,
                        made_at=None if has_recipe else str(made_at or ""))


def item(row: dict, *, memo: Optional[dict] = None) -> dict:
    """One store row as a Made item. The model that made it is ``model``
    {id, name, cloud} — :func:`make.model_named`, the ONE reader every page
    and "Try other models" use (model shelf M2 fix pass: an item made before
    picks were kept is named from its run record; the cloud route as the
    record says; no model recorded says so, never a guess). ``pick`` keeps
    WHY okuro chose it (``meta.run.pick``; owner decisions 6c6c7dd8,
    672cee4e). ``memo`` shares the Recipe / Edit lookups of
    :func:`make.change_ways` and the models' names across one listing."""
    from okuro.media.made_scope import from_normal
    from okuro.media.make import change_ways, user_words_of

    memo = {} if memo is None else memo
    meta = row.get("meta") or {}
    recipe = meta.get("recipe") or {}
    kind = _kind_of(row)
    # a Module's linked extra (a normal map beside a depth map) carries no
    # recipe of its own: the Module that made it names it, not "Draw"
    ability = (recipe.get("ability") or meta.get("module")
               or _ABILITY_OF_KIND.get(row["kind"]))
    picture_kind = meta.get("picture_kind")
    words = recipe.get("words")
    # the card's flags read THE one words reader (make.user_words_of, model
    # shelf M4a): what "Make again" / "Longer" / "Tweak" would send
    has_recipe = bool(user_words_of(row) and recipe.get("ability"))
    from okuro.media.file_media import fits_of, media_of

    return {
        "id": row["id"],
        "kind": kind,
        # what the file IS as a medium a Studio wire carries, and the other
        # ports it fits (a two-tone picture fits a mask port) — media/
        # file_media, from stored fields only: a listing opens no file
        "media": media_of(row),
        "fits": fits_of(row),
        "mime": row.get("mime"),
        "byte_size": row.get("byte_size"),
        "width": row.get("width"),
        "height": row.get("height"),
        "name": name_of(row, has_recipe=has_recipe),
        "words": words,
        "ability": ability,
        "ability_name": ABILITY_NAMES.get(ability or "") or _module_label(ability),
        "duration_s": _duration(row),
        "made_at": recipe.get("made_at") or meta.get("file_mtime") or row.get("created_at"),
        "wall_s": recipe.get("wall_s"),
        "quality": recipe.get("quality"),
        "has_recipe": has_recipe,
        "can_again": has_recipe,
        "can_longer": has_recipe and ability == "film",
        # isolated work (okuro.extensions.isolation) never goes to chat: chat
        # may reach a cloud model
        "can_chat": not _isolated(),
        "url": f"/api/assets/media/{row['id']}/file",
        # thumbs up (1) / down (-1) — a bounded signal for Auto (p6, U6);
        # rated only when okuro knows which engine made it (a recipe)
        "rating": meta.get("rating"),
        # the owner's free-text verdict on this one (R5) — rating + comment
        # are what recipes.verdicts reads for a Recipe test
        "comment": meta.get("comment"),
        # the judge sheet's taps and tags ({criteria, tags, at}; ai_models/judge_sheet)
        "judge": meta.get("judge"),
        "can_rate": bool(recipe.get("engine")),
        # a derived picture (depth / normal / mask) is a picture of this kind;
        # extras = the other maps the same run made, linked to it
        "picture_kind": picture_kind,
        "extras": meta.get("extras") or [],
        "extra_of": meta.get("extra_of"),
        # what it was made FROM: the picture See looked at or Shape built
        # from, the recording Listen wrote down (p7)
        "made_from": _made_from(meta.get("from_asset")
                                or (recipe.get("settings") or {}).get("image")
                                or (recipe.get("settings") or {}).get("audio"))
        if ability in ("see", "listen", "shape") or picture_kind else None,
        # levers W1-runs: a same-seed tweak re-run of an earlier result, and
        # whether this one can be tweaked (a Recipe version + a seed to keep)
        "tweak": _tweak_of(meta),
        "can_tweak": bool(has_recipe and recipe.get("seed") is not None
                          and (meta.get("run") or {}).get("recipe_id")),
        # owner decision C: the ONE "Change" entry — "change" (the note worked
        # into the words by the Recipe's translator, same seed) and/or "edit"
        # (the result + the note to the live Edit of its kind); [] = no entry
        "change_ways": change_ways(row, memo=memo),
        # okuro-produce P2: what the model got, beside the user's own words
        **dict(zip(("model_words", "translated"), _model_words(meta, words))),
        "generation_comments": _generation_comments(meta),
        # camera v1: what was asked, what the model got, what the check said (only when set)
        **({"camera": cam} if (cam := _camera_view(meta)) else {}),
        # what the run was asked for, in words ("9 seconds · 3 hops") — media/
        # run_format, the one reader; absent for a result made at the default
        **({"format_label": fl} if (fl := _format_label(meta, ability, memo)) else {}),
        # the model that made it ({id, name, cloud}; model shelf M2: the one
        # reader), why okuro chose it ({model, name, rule, says}) and its
        # place in one make of several models ({group, index, total})
        "model": _model(row, memo),
        "pick": _pick(meta, ability, memo),
        "compare": _compare(meta),
        # inside an isolation, normal okuro's result read through: shown, used
        # to make something new, never changed here (media/made_scope)
        **(_READ_ONLY if from_normal(row) else {}),
    }


def _format_label(meta: dict, ability: Optional[str], memo: dict) -> Optional[str]:
    """``run_format.label`` of the result's run record, its Module row read once
    per listing."""
    run = meta.get("run") or {}
    if not run.get("user_params") and not run.get("driver"):
        return None
    from okuro.media import make, run_format

    mod = (_memo(memo, ("format-module", ability), lambda: make._module_row(ability))
           if ability else None)
    return run_format.label(run, mod)


def _memo(memo: dict, key: tuple, read):
    if key not in memo:
        try:
            memo[key] = read()
        except Exception as exc:  # noqa: BLE001 — a name never breaks Made
            log.debug("made: %s not read: %s", key, exc)
            memo[key] = None
    return memo[key]


def _model(row: dict, memo: dict) -> dict:
    """``{id, name, cloud}`` of the model that made this result
    (:func:`make.model_named`), its name read once per listing."""
    from okuro.media import make

    return make.model_named(row, name=lambda m: _memo(memo, ("pick-name", m),
                                                      lambda: make.engine_name(m)))


def _pick(meta: dict, ability: Optional[str], memo: dict) -> Optional[dict]:
    """``{model, name, rule, says}`` from the result's ``meta.run.pick`` (the
    model shelf's record: model, kind, kind_by, rule) — the name read where
    the ability map reads it, ``says`` the rule's plain words. None when
    the result records no pick (made before M1, a test render, elsewhere)."""
    from okuro.media import make

    pick = (meta.get("run") or {}).get("pick")
    if not isinstance(pick, dict) or not pick.get("model"):
        return None
    model, rule, kind = str(pick["model"]), pick.get("rule"), pick.get("kind")
    name = _memo(memo, ("pick-name", model), lambda: make.engine_name(model))
    kind_name = None
    if kind and ability:
        kinds = _memo(memo, ("pick-kinds", ability), lambda: make.shelf_kinds(ability)) or []
        kind_name = next((k.get("name") for k in kinds if k.get("id") == kind), None)
    module = (_memo(memo, ("pick-module", ability), lambda: _module_label(ability))
              or ABILITY_NAMES.get(ability or "") or ability or "")
    return {"model": model, "name": name, "rule": rule,
            "says": make.pick_says(model, rule, name=name, kind=kind_name or kind,
                                   module=module)}


def _compare(meta: dict) -> Optional[dict]:
    cmp = (meta.get("run") or {}).get("compare")
    if not isinstance(cmp, dict) or not cmp.get("group"):
        return None
    return {k: cmp.get(k) for k in ("group", "index", "total")}


def _camera_view(meta: dict) -> Optional[dict]:
    """The camera of a Made result as the card shows it: ``{requested, sentence, sent,
    checked}`` — read from the request record (``meta.recipe.camera``) and the run's
    prompt step (``meta.run.prompt.camera``: sent per attribute with its badge, checked
    with its outcome and, for a conflict, the notice). None when no camera was set —
    the item is then exactly what it was."""
    from okuro.inference import camera as C

    step = ((meta.get("run") or {}).get("prompt") or {})
    rec = step.get("camera") if isinstance(step.get("camera"), dict) else {}
    requested = (meta.get("recipe") or {}).get("camera") or rec.get("requested")
    if not isinstance(requested, dict) or not requested:
        return None
    try:
        sentence = C.sentence(C.validate(requested))
    except C.CameraError:           # a record from before a vocabulary change: say it plainly
        sentence = ""
    return {"requested": requested, "sentence": sentence, "sent": rec.get("sent"),
            "checked": rec.get("checked")}


def _model_words(meta: dict, words: Optional[str]) -> tuple[Optional[str], bool]:
    """``(what the model got, did the Recipe's translator make it)``: the
    run's prompt step (``meta.run.prompt``), else — a run recorded before
    it — the positive text the submitted graph carried. None when the
    model got the user's words exactly as typed."""
    run = meta.get("run") or {}
    step = run.get("prompt") if isinstance(run.get("prompt"), dict) else {}
    translated = bool(step.get("translated"))
    sent = step.get("sent") if step else (run.get("executed") or {}).get("prompt_sent")
    if not isinstance(sent, str) or not sent.strip():
        return None, translated
    if not translated and sent.strip() == (words or "").strip():
        return None, False
    return sent, translated


def _tweak_of(meta: dict) -> Optional[dict]:
    run = meta.get("run") or {}
    levers = {k: v for k, v in (run.get("levers") or {}).items()
              if isinstance(v, dict) and v.get("changed")}
    if not (run.get("tweak_of") or run.get("tweak_group") or levers):
        return None
    step = run.get("prompt") if isinstance(run.get("prompt"), dict) else {}
    return {"of": run.get("tweak_of"), "group": run.get("tweak_group"),
            "words": run.get("tweak_words"), "levers": levers,
            # "Change it": every note this result carries, oldest first
            "changes": list(step.get("changes") or []),
            # model shelf M5: what a re-make in another format / an extend
            # changed (meta.run.changes: {way, format[, size, module]})
            "run_changes": run.get("changes")}


def _made_from(asset_id: Optional[str]) -> Optional[dict]:
    """The input an item was made from, as ``{"id", "kind", "name", "url"}``."""
    if not asset_id:
        return None
    from okuro.assets import store

    try:
        row = store.get_asset(str(asset_id))
    except Exception:  # noqa: BLE001 — a missing input never breaks the item
        row = None
    if not row:
        return None
    kind = {"image": "picture", "illustration": "picture", "video": "clip",
            "audio": "sound"}.get(row["kind"], row["kind"])
    from okuro.media.file_media import fits_of, media_of

    return {"id": row["id"], "kind": kind, "name": display_name(None, row.get("title"), kind),
            "url": f"/api/assets/media/{row['id']}/file", "mime": row.get("mime"),
            "media": media_of(row), "fits": fits_of(row)}


#: An item named from its title: no words and no prompt (:func:`name_of` then cleans
#: the title and, for a series, adds its day — text no LIKE on the raw title finds).
_NAMED_BY_TITLE = ("COALESCE(json_extract(a.meta, '$.recipe.words'), '') = '' "
                   "AND COALESCE(json_extract(a.meta, '$.prompt'), '') = ''")


def _named_like(db: Any, where: str, params: list, q: str) -> list[str]:
    """The ids of the title-named items of a view whose NAME — what its tile
    shows (:func:`name_of`) — contains ``q``, case and spacing aside."""
    from okuro.assets import store

    rows = [store._row_to_dict(r) for r in db.fetchall(
        f"SELECT a.* FROM assets a WHERE {where} AND {_NAMED_BY_TITLE}", tuple(params))]
    if not rows:
        return []
    store._attach_tags(rows, db)          # a tag makes a sound music: its noun
    needle = " ".join(q.split()).casefold()
    return [r["id"] for r in rows if needle in " ".join(name_of(r).split()).casefold()]


def _where(filter_id: str, q: Optional[str], folder: Optional[str] = None,
           tries: Optional[str] = None, *, scope: Optional[tuple[str, list]] = None,
           medium: Optional[str] = None, db: Any) -> tuple[str, list]:
    """The view's condition over ``assets a`` in ``db`` (the store it is run on).
    ``scope`` = its folder / Tries part when the caller built it (:func:`views`),
    else built here. ``medium`` = one of Studio's library kinds (:data:`MEDIA`)
    on top of the filter. ``q`` finds an item by the words it was made from, its
    title, or the name its tile shows (:func:`name_of`)."""
    from okuro.media.made_folders import scope_sql

    if filter_id not in FILTERS:
        raise KeyError(filter_id)
    if medium is not None and medium not in MEDIA:
        raise KeyError(medium)
    conds = [FILTERS[filter_id][1], _NOT_TEST]
    if medium is not None:
        conds.append(MEDIA[medium])
    params: list = []
    # Made folders: one folder's own results, the results in none, or one
    # model's Tries (media/made_folders)
    part, scope_params = scope if scope is not None else scope_sql(folder, tries)
    if part:
        conds.append(part)
        params += scope_params
    if q:
        named = _named_like(db, " AND ".join(conds), params, q)
        like = f"%{q}%"
        conds.append("(a.title LIKE ? OR json_extract(a.meta, '$.recipe.words') LIKE ? "
                     "OR json_extract(a.meta, '$.prompt') LIKE ? "
                     "OR a.id IN (SELECT value FROM json_each(?)))")
        params = params + [like, like, like, json.dumps(named)]
    return " AND ".join(conds), params


def _scopes(folder: Optional[str], tries: Optional[str], db: Any) -> list[tuple[Any, bool, tuple]]:
    """``[(store, from normal, (folder/Tries SQL, params))]`` — every store a
    view reads: ``db``; inside an isolation also normal okuro (okuro.db, read
    through — media/made_scope), its folder part read from ``db``'s folders
    (an isolation files normal results in ITS folders) and a run's ids found
    once for both."""
    from okuro.media.made_folders import RUN, scope_sql
    from okuro.media.made_scope import normal_of

    normal = normal_of(db)
    if normal is None:
        return [(db, False, scope_sql(folder, tries))]
    run = None
    if folder and str(folder).startswith(RUN):
        from okuro.media.made_runs import member_ids

        run = member_ids(str(folder)[len(RUN):], db=db)
    return [(db, False, scope_sql(folder, tries, run_members=run)),
            (normal, True, scope_sql(folder, tries, members=db, run_members=run))]


def views(filter_id: str = "all", q: Optional[str] = None, folder: Optional[str] = None,
          tries: Optional[str] = None, *, db: Any = None,
          medium: Optional[str] = None) -> list[tuple[Any, bool, str, list]]:
    """``[(store, from normal, where, params)]`` of a Made view (filter, words,
    folder, Tries, a library kind): one entry outside an isolation, two inside
    one (its own store first, then normal okuro read through). Raises
    ``KeyError`` for an unknown filter or kind."""
    from okuro.assets import store

    db = db or store.get_db()
    return [(d, normal, *_where(filter_id, q, scope=s, medium=medium, db=d))
            for d, normal, s in _scopes(folder, tries, db)]


def merged(parts: list[tuple[Any, bool, str, list]], *, cols: str = "a.*",
           limit: Optional[int] = None) -> list[dict]:
    """The rows of a view (:func:`views`) newest first: each store in its own
    order (:data:`MADE_AT_SQL`, then rowid), the stores merged by that time —
    at the same time the scope's own row first — so offset paging is stable
    across both; rows read through from normal okuro are marked
    (made_scope.mark). ``limit`` = how many from the top (each store gives at
    most that many)."""
    from okuro.media.made_scope import mark

    cut = " LIMIT ?" if limit is not None else ""
    got: list[tuple[tuple, dict]] = []
    for d, normal, where, params in parts:
        args = tuple(params) + ((int(limit),) if limit is not None else ())
        for r in d.fetchall(f"SELECT {cols}, {MADE_AT_SQL} AS _t, a.rowid AS _rid FROM assets a "
                            f"WHERE {where} ORDER BY {MADE_AT_SQL} DESC, a.rowid DESC{cut}", args):
            row = dict(r)
            key = (str(row.pop("_t") or ""), 0 if normal else 1, int(row.pop("_rid")))
            got.append((key, mark(row) if normal else row))
    rows = [r for _, r in got]
    if len(parts) > 1:
        got.sort(key=lambda x: x[0], reverse=True)
        seen: set = set()       # an id both stores hold (never expected) shows once
        rows = [r for _, r in got if not (r["id"] in seen or seen.add(r["id"]))]
    return rows[:limit] if limit is not None else rows


def _with_folders(items: list[dict], db: Any) -> list[dict]:
    """Each item's ``folder_id`` (the user's Made folder it sits in, or None)."""
    from okuro.media.made_folders import folder_of

    if items:
        where = folder_of([it["id"] for it in items], db=db)
        for it in items:
            it["folder_id"] = where.get(it["id"])
    return items


#: When a Made result was made, over ``assets a`` — the time Made orders by
#: (its recipe's, else its file's, else when the store learned of it).
MADE_AT_SQL = ("COALESCE(json_extract(a.meta, '$.recipe.made_at'), "
               "json_extract(a.meta, '$.file_mtime'), a.created_at)")


def list_made(*, filter_id: str = "all", q: Optional[str] = None, limit: int = 60,
              offset: int = 0, folder: Optional[str] = None, tries: Optional[str] = None,
              db: Any = None, medium: Optional[str] = None) -> list[dict]:
    """Newest first. Raises ``KeyError`` for an unknown filter or kind.
    ``folder`` = a Made folder's id (its own results) or ``"none"`` (in no
    folder); ``tries`` = one model's test results (media/made_folders);
    ``medium`` = one of Studio's library kinds (:data:`MEDIA`). Inside an
    isolation: its own results AND normal okuro's (read through, each marked
    ``from_scope``/``read_only`` — media/made_scope), merged newest first."""
    from okuro.assets import store
    from okuro.media.made_scope import attach_tags

    db = db or store.get_db()
    parts = views(filter_id, q, folder, tries, db=db, medium=medium)
    if len(parts) == 1:
        where, params = parts[0][2], parts[0][3]
        rows = db.fetchall(
            f"SELECT a.* FROM assets a WHERE {where} "
            f"ORDER BY {MADE_AT_SQL} DESC, "
            "a.rowid DESC LIMIT ? OFFSET ?", tuple(params + [int(limit), int(offset)]))
    else:
        # inside an isolation: its own results and normal okuro's, one order
        rows = merged(parts, limit=int(offset) + int(limit))[int(offset):]
    out = [store._row_to_dict(r) for r in rows]
    if out:
        attach_tags(out, db)
    memo: dict = {}
    items = [item(r, memo=memo) for r in out]
    return _with_folders(_with_set_links(items, db), db)


def items_of(asset_ids, *, db: Any = None, memo: Optional[dict] = None) -> list[dict]:
    """These results as Made items (as :func:`list_made` gives them: run
    links and folder included), in the order given, each once. A result that
    left the store is skipped. Made runs (media/made_runs) hydrate a page
    with it."""
    from okuro.assets import store
    from okuro.media.made_scope import attach_tags, by_ids

    order = list(dict.fromkeys(str(i) for i in asset_ids if i))
    if not order:
        return []
    db = db or store.get_db()
    found: dict[str, dict] = {}
    for chunk in _chunks(order):
        # the scope's store, then (inside an isolation) normal okuro read through
        for aid, row in by_ids(chunk, db, cond=NOT_DELETED).items():
            found[aid] = store._row_to_dict(row)
    out = [found[a] for a in order if a in found]
    if out:
        attach_tags(out, db)
    memo = {} if memo is None else memo
    return _with_folders(_with_set_links([item(r, memo=memo) for r in out], db), db)


def tweak_group(asset_id: str, *, db: Any = None) -> Optional[dict]:
    """The original of ``asset_id``'s tweak group and every tweak of it, oldest
    first: ``{"group", "items": [Made item + "levers" (every lever's value /
    default / changed)]}``. None for an unknown item. An item never tweaked
    is a group of one."""
    from okuro.assets import store
    from okuro.extensions.isolation import normal_store
    from okuro.media.made_scope import attach_tags, by_ids, mark, normal_of

    db = db or store.get_db()
    hit = by_ids([asset_id], db, through=normal_store(db)).get(str(asset_id))
    if not hit:
        return None
    row = store._row_to_dict(hit)
    run = (row.get("meta") or {}).get("run") or {}
    group = run.get("tweak_group") or row["id"]
    sql = ("SELECT a.*, a.rowid AS _rid FROM assets a WHERE a.id = ? "
           "OR json_extract(a.meta, '$.run.tweak_group') = ? ORDER BY a.created_at, a.rowid")
    # inside an isolation a tweak of normal okuro's result lives here, its original there
    got = [(dict(r), 1) for r in db.fetchall(sql, (group, group))]
    normal = normal_of(db)
    if normal is not None:
        got += [(mark(dict(r)), 0) for r in normal.fetchall(sql, (group, group))]
        got.sort(key=lambda x: (str(x[0]["created_at"] or ""), -x[1], int(x[0]["_rid"])))
    out = []
    for r, _ in got:
        r.pop("_rid", None)
        out.append(store._row_to_dict(r))
    if out:
        attach_tags(out, db)
    items = []
    memo: dict = {}
    for r in out:
        it = item(r, memo=memo)
        it["levers"] = ((r.get("meta") or {}).get("run") or {}).get("levers") or {}
        items.append(it)
    return {"group": group, "items": items}


# --- Prompt Sets P5: the Made group of a run --------------------------------------
# A run's results are linked to it through the ROWS TABLE only. meta.run.set
# is not read here: a result Make served from the store for an identical
# request (`served: "made"`) keeps the record of the run that first made it,
# yet it fills a row of every later run that asked for it. A run still
# "proposed" was never said yes to and has no group.

_SAID_YES = "r.state != 'proposed'"
_CHUNK = 500


def _chunks(values: list, n: int = _CHUNK):
    for i in range(0, len(values), n):
        yield values[i:i + n]


def set_links(asset_ids, *, db: Any = None) -> dict[str, list[dict]]:
    """``{asset id: [{"run", "row"}, …]}`` — every row of a run said yes to
    that the result fills, newest run first. A result outside any run is
    absent. Read from ``prompt_set_rows.asset_id`` only — of the running
    scope's store: an isolation keeps its own runs (since 2026-11-01), and a
    store that has none yet answers {}."""
    from okuro.assets import store

    from okuro.extensions.isolation import normal_store

    ids = sorted({str(i) for i in asset_ids if i})
    if not ids:
        return {}
    db = db or store.get_db()
    out: dict[str, list[dict]] = {}
    # inside an isolation, normal okuro's results it reads through keep normal's runs
    normal = normal_store(db)
    try:
        for d in (db, normal):
            if d is None:
                continue
            for chunk in _chunks(ids):
                marks = ",".join("?" for _ in chunk)
                rows = d.fetchall(
                    "SELECT w.asset_id, w.run_id, w.idx FROM prompt_set_rows w "
                    "JOIN prompt_set_runs r ON r.id = w.run_id "
                    f"WHERE w.asset_id IN ({marks}) AND {_SAID_YES} "
                    "ORDER BY r.created_at DESC, r.id, w.idx", tuple(chunk))
                for r in rows:
                    r = dict(r)
                    out.setdefault(r["asset_id"], []).append({"run": r["run_id"], "row": int(r["idx"])})
    except Exception as exc:  # noqa: BLE001 — a group link never breaks Made
        log.warning("made: set links not read: %s", exc)
        return {}
    return out


def _with_set_links(items: list[dict], db: Any) -> list[dict]:
    links = set_links([it["id"] for it in items], db=db)
    for it in items:
        it["set_groups"] = links.get(it["id"], [])
    return items


def _output_of(module_id: Optional[str], memo: dict) -> Optional[str]:
    """The kind a Module makes (its ``output.type``), read from data."""
    if not module_id:
        return None
    if module_id not in memo:
        try:
            from okuro.ai_models import recipes as R

            m = R.get_module(module_id)
            memo[module_id] = ((m or {}).get("output") or {}).get("type")
        except Exception:  # noqa: BLE001
            memo[module_id] = None
    return memo[module_id]


def _words_of(prompt: dict) -> dict:
    """What a group card needs of the frozen Prompt: its words in order and
    its sets as frozen (the card shows each set's name in its place, painted
    by the same rule as the Make box's chips)."""
    sets = [s for s in (prompt.get("sets") or []) if isinstance(s, dict)]
    segments = [s for s in (prompt.get("segments") or []) if isinstance(s, dict)]
    return {"segments": segments, "sets": sets}


def _engines_of(run: dict) -> list[dict]:
    """The models a run makes with (prompt_sets.run.engines_view — the one
    reader the run view uses too); [] when unreadable."""
    from okuro.media.prompt_sets.run import engines_view

    try:
        return engines_view(run)
    except (TypeError, ValueError) as exc:
        log.warning("made: the models of run %s not read: %s", run.get("id"), exc)
        return []


def picks(asset_ids, *, db: Any = None) -> dict[str, Optional[dict]]:
    """``{asset id: pick}`` (:func:`_pick`) for these results — what each
    row of a Prompt Set run shows (GET /api/prompt-sets/runs/{id}). A result
    that left the store is absent."""
    from okuro.assets import store

    ids = sorted({str(i) for i in asset_ids if i})
    if not ids:
        return {}
    db = db or store.get_db()
    out: dict[str, Optional[dict]] = {}
    memo: dict = {}
    for chunk in _chunks(ids):
        marks = ",".join("?" for _ in chunk)
        for row in db.fetchall(f"SELECT a.* FROM assets a WHERE a.id IN ({marks})", tuple(chunk)):
            d = store._row_to_dict(row)
            meta = d.get("meta") or {}
            out[d["id"]] = _pick(meta, (meta.get("recipe") or {}).get("ability")
                                 or meta.get("module"), memo)
    return out


def model_words_of(words: dict, *, db: Any = None) -> dict[str, Optional[str]]:
    """``{asset id: what its model got}`` for these results, each read against
    the person's words given for it (``words`` = {asset id: words}) — the same
    reading as an item's ``model_words`` (:func:`_model_words`): None when the
    model got them exactly as typed. A result that left the store is absent.
    What a finished item of Make's running-jobs bars shows (media/make_running)."""
    from okuro.assets import store

    ids = sorted({str(i) for i in words if i})
    if not ids:
        return {}
    db = db or store.get_db()
    out: dict[str, Optional[str]] = {}
    for chunk in _chunks(ids):
        marks = ",".join("?" for _ in chunk)
        for row in db.fetchall(f"SELECT a.* FROM assets a WHERE a.id IN ({marks})", tuple(chunk)):
            d = store._row_to_dict(row)
            out[d["id"]] = _model_words(d.get("meta") or {}, words.get(d["id"]))[0]
    return out


#: Model shelf M2: the compares an EXISTING Made item joined without being made
#: in them — ``meta.compare_in`` = [{group, index, total}]. Its own make's
#: compare stays ``meta.run.compare`` (the record of what ran is never rewritten).
COMPARE_IN = "compare_in"
_COMPARE_KEYS = ("group", "index", "total")


def join_compare(asset_id: str, compare: dict, *, db: Any = None) -> None:
    """``asset_id`` joins the compare ``{group, index, total}`` without being
    made in it: the original of "Try other models" (index 0, owner decision
    8e360ef3 place 3 — "next to the original") or an identical repeat Made
    answered with the item it already had. ONE atomic append to
    ``meta.compare_in`` (no read-modify-write a rating could race). Raises
    ``ValueError`` when the item is gone."""
    from okuro.assets import store

    db = db or store.get_db()
    entry = json.dumps({k: compare.get(k) for k in _COMPARE_KEYS})
    # ONE statement: it autocommits atomically (okuro.db.sqlite.execute)
    cur = db.execute(
        "UPDATE assets SET meta = json_set(COALESCE(meta, '{}'), '$.compare_in', "
        "json_insert(COALESCE(json_extract(meta, '$.compare_in'), json('[]')), '$[#]', "
        "json(?))) WHERE id = ?", (entry, str(asset_id)))
    if not getattr(cur, "rowcount", 0):
        # inside an isolation, normal okuro's result is read here, never written
        store.refuse_if_normal([asset_id], db)
        raise ValueError("that item is no longer in Made")


def _member(meta: dict, group: str) -> Optional[dict]:
    """This item's place in compare ``group``: its own make's, else the one
    it joined (:func:`join_compare`)."""
    own = (meta.get("run") or {}).get("compare")
    if isinstance(own, dict) and own.get("group") == group:
        return {k: own.get(k) for k in _COMPARE_KEYS}
    for c in meta.get(COMPARE_IN) or []:
        if isinstance(c, dict) and c.get("group") == group:
            return {k: c.get(k) for k in _COMPARE_KEYS}
    return None


def compare_group(group: str, *, db: Any = None) -> Optional[dict]:
    """One make of several models (model chips) as Made shows it — the mirror
    of a run's :func:`set_group`: ``{"group": {group, total, module, seed,
    made_at}, "items"}``, the items in their compare index order, each with
    its ``pick`` and its ``compare`` IN THIS GROUP. Linked by
    ``meta.run.compare.group`` (the make job's field, recorded once at its
    run) and by ``meta.compare_in`` (model shelf M2: an item that joined —
    the original of "Try other models" is index 0 from the moment the try
    starts). None when no result carries the group."""
    from okuro.assets import store
    from okuro.extensions.isolation import normal_store
    from okuro.media.made_scope import attach_tags, mark

    db = db or store.get_db()
    g = str(group)
    sql = ("SELECT a.*, a.rowid AS _rid FROM assets a WHERE json_extract(a.meta, '$.run.compare.group') = ? "
           "OR EXISTS (SELECT 1 FROM json_each(a.meta, '$.compare_in') j "
           "WHERE json_extract(j.value, '$.group') = ?) ORDER BY a.created_at, a.rowid")
    got = [(dict(r), 1) for r in db.fetchall(sql, (g, g))]
    normal = normal_store(db)
    if normal is not None:              # inside an isolation: normal okuro's group, read through
        got += [(mark(dict(r)), 0) for r in normal.fetchall(sql, (g, g))]
        got.sort(key=lambda x: (str(x[0]["created_at"] or ""), -x[1], int(x[0]["_rid"])))
    out = []
    for r, _ in got:
        r.pop("_rid", None)
        out.append(store._row_to_dict(r))
    if not out:
        return None
    place = {r["id"]: _member(r.get("meta") or {}, g) or {} for r in out}
    out.sort(key=lambda r: int(place[r["id"]].get("index") or 0))      # stable: then made order
    attach_tags(out, db)
    memo: dict = {}
    items = _with_set_links([{**item(r, memo=memo), "compare": place[r["id"]] or None}
                             for r in out], db)
    # the summary is the group's OWN make (an item that joined was made before it)
    made_here = [r for r in out if _member({"run": (r.get("meta") or {}).get("run")}, g)]
    meta = (made_here or out)[0].get("meta") or {}
    run, recipe = meta.get("run") or {}, meta.get("recipe") or {}
    own = {r["id"] for r in made_here or out}
    when = [str(i["made_at"]) for i in items if i.get("made_at") and i["id"] in own]
    totals = [int(p["total"]) for p in place.values() if p.get("total") is not None]
    return {"group": {"group": g, "total": max(totals) if totals else None,
                      "module": run.get("module") or recipe.get("ability"),
                      "seed": recipe.get("seed"), "made_at": min(when) if when else None},
            "items": items}


def _run_chunks(ids: list[str], db: Any, normal: Any, done: dict):
    """``(store, ids)`` chunks to read runs from: ``db``'s, then — for the ids
    not found there yet (``done``) — ``normal``'s (None: none)."""
    for chunk in _chunks(ids):
        yield db, chunk
    if normal is not None:
        rest = [i for i in ids if i not in done]
        for chunk in _chunks(rest):
            yield normal, chunk


def set_groups(run_ids, *, db: Any = None) -> dict[str, dict]:
    """One summary per run said yes to, for its group card: ``{"run",
    "state", "module", "output" (the kind it makes), "count" (rows said yes
    to), "total" (rows), "results" (distinct results so far), "failed",
    "prompt" ({segments, sets: [{id, name}]}), "made_at", "engines" (the
    models it makes with — model chips: :func:`_engines_of`)}``. A proposed or
    unknown run is absent. Read from the running scope's store, as
    :func:`set_links`."""
    from okuro.assets import store
    from okuro.extensions.isolation import normal_store

    ids = sorted({str(i) for i in run_ids if i})
    if not ids:
        return {}
    db = db or store.get_db()
    out: dict[str, dict] = {}
    memo: dict = {}
    try:
        # the scope's runs first; inside an isolation, normal okuro's runs read through
        for d, chunk in _run_chunks(ids, db, normal_store(db), out):
            marks = ",".join("?" for _ in chunk)
            rows = d.fetchall(
                "SELECT r.id, r.state, r.module, r.prompt, r.count, r.created_at,"
                " r.confirmed_at, r.finished_at, r.engines, r.recipe_id, r.recipe_version,"
                " (SELECT COUNT(*) FROM prompt_set_rows w WHERE w.run_id = r.id) AS total,"
                " (SELECT COUNT(DISTINCT w.asset_id) FROM prompt_set_rows w"
                "   WHERE w.run_id = r.id AND w.asset_id IS NOT NULL) AS results,"
                " (SELECT COUNT(*) FROM prompt_set_rows w"
                "   WHERE w.run_id = r.id AND w.state = 'failed') AS failed"
                f" FROM prompt_set_runs r WHERE r.id IN ({marks}) AND {_SAID_YES}", tuple(chunk))
            for r in rows:
                r = dict(r)
                try:
                    prompt = json.loads(r.get("prompt") or "{}")
                except (TypeError, ValueError):
                    prompt = {}
                out[r["id"]] = {
                    "run": r["id"], "state": r["state"], "module": r["module"],
                    "output": _output_of(r["module"], memo),
                    "count": int(r["count"] or 0), "total": int(r["total"] or 0),
                    "results": int(r["results"] or 0), "failed": int(r["failed"] or 0),
                    "prompt": _words_of(prompt if isinstance(prompt, dict) else {}),
                    "made_at": r.get("confirmed_at") or r.get("created_at"),
                    "engines": _engines_of(r),
                }
    except Exception as exc:  # noqa: BLE001 — a group card never breaks Made
        log.warning("made: set groups not read: %s", exc)
        return {}
    return out


def set_group(run_id: str, *, db: Any = None) -> Optional[dict]:
    """One run's group: its summary and its results as Made items, in row
    order, each once — ``{"group", "items"}``; each item carries ``engine``
    (the model its row ran on — model chips: rows x models — else the model
    that made it) and its ``pick``. None for an unknown run or one still
    proposed. A row whose result left the store is skipped. Inside an
    isolation, a run of normal okuro's is read there (read through, its
    results marked read-only)."""
    from okuro.assets import store
    from okuro.extensions.isolation import normal_store
    from okuro.media.made_scope import attach_tags, by_ids

    db = db or store.get_db()
    summary = set_groups([run_id], db=db).get(str(run_id))
    if summary is None:
        return None
    normal = normal_store(db)
    home = db
    if normal is not None and not db.fetchone("SELECT 1 FROM prompt_set_runs WHERE id = ?",
                                                (str(run_id),)):
        home = normal                 # the run is normal okuro's: its rows and results are there
    order: list[str] = []
    engine_of: dict[str, Optional[str]] = {}
    for r in home.fetchall("SELECT asset_id, engine FROM prompt_set_rows WHERE run_id = ?"
                           " AND asset_id IS NOT NULL ORDER BY idx", (str(run_id),)):
        r = dict(r)
        a = r["asset_id"]
        if a not in order:
            order.append(a)
            engine_of[a] = r.get("engine")
    found: dict[str, dict] = {}
    for chunk in _chunks(order):
        for aid, row in by_ids(chunk, db, through=normal).items():
            found[aid] = store._row_to_dict(row)
    out = [found[a] for a in order if a in found]
    if out:
        attach_tags(out, db)
    memo: dict = {}
    items = _with_set_links([item(r, memo=memo) for r in out], db)
    for r, it in zip(out, items):
        it["engine"] = (engine_of.get(r["id"])
                        or ((r.get("meta") or {}).get("run") or {}).get("model_ref"))
    return {"group": summary, "items": items}


def counts(*, q: Optional[str] = None, folder: Optional[str] = None,
           tries: Optional[str] = None, db: Any = None) -> dict[str, int]:
    """How many items each filter holds (for the filter chips) — inside
    ``folder`` / ``tries`` when given (as :func:`list_made`). Inside an
    isolation: its own and normal okuro's, as the listing shows them."""
    from okuro.assets import store

    db = db or store.get_db()
    scopes = _scopes(folder, tries, db)          # a run's ids found once for every filter
    return {fid: _count(fid, q, scopes) for fid in FILTERS}


def count(filter_id: str = "all", *, q: Optional[str] = None, folder: Optional[str] = None,
          tries: Optional[str] = None, db: Any = None, medium: Optional[str] = None) -> int:
    """How many items one filter holds (:func:`counts` for one filter), of one
    library kind when ``medium`` is given."""
    from okuro.assets import store

    db = db or store.get_db()
    return _count(filter_id, q, _scopes(folder, tries, db), medium=medium)


def _count(filter_id: str, q: Optional[str], scopes: list, medium: Optional[str] = None) -> int:
    n = 0
    for d, _normal, scope in scopes:
        where, params = _where(filter_id, q, scope=scope, medium=medium, db=d)
        row = d.fetchone(f"SELECT COUNT(*) AS n FROM assets a WHERE {where}", tuple(params))
        n += int(row["n"]) if row else 0
    return n


def media_counts(*, filter_id: str = "all", q: Optional[str] = None, folder: Optional[str] = None,
                 tries: Optional[str] = None, db: Any = None) -> dict[str, int]:
    """How many items each of Studio's library kinds (:data:`MEDIA`) holds in a
    view — its kind chips' counts."""
    from okuro.assets import store

    db = db or store.get_db()
    scopes = _scopes(folder, tries, db)
    return {m: _count(filter_id, q, scopes, medium=m) for m in MEDIA}


def _local_day(when: Any, zone: Any) -> str:
    """A stored time (ISO, "YYYY-MM-DD HH:MM:SS" = UTC) as the viewer's calendar
    day, YYYY-MM-DD; "" when it reads as no time."""
    from datetime import datetime, timezone

    s = str(when or "").strip()
    if not s:
        return ""
    try:
        t = datetime.fromisoformat(s.replace("Z", "+00:00").replace(" ", "T", 1))
    except ValueError:
        return s[:10] if len(s) >= 10 and s[4] == "-" else ""
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return t.astimezone(zone).date().isoformat()


def day_runs(*, filter_id: str = "all", q: Optional[str] = None, folder: Optional[str] = None,
             tries: Optional[str] = None, medium: Optional[str] = None, tz: Optional[str] = None,
             db: Any = None) -> list[dict]:
    """A view cut by DAY, in exactly the order :func:`list_made` pages it:
    ``[{day, n}]``, each a run of consecutive items made on one calendar day of
    the viewer (``tz``: an IANA zone, else UTC). A run's start is the sum of the
    runs before it, so a page at any offset falls into its day without reading
    anything before it (Studio's Library lays out every item it never loaded)."""
    from zoneinfo import ZoneInfo

    from okuro.assets import store

    try:
        zone: Any = ZoneInfo(tz) if tz else None
    except Exception:  # noqa: BLE001 — an unknown zone reads as UTC
        zone = None
    if zone is None:
        from datetime import timezone

        zone = timezone.utc
    db = db or store.get_db()
    parts = views(filter_id, q, folder, tries, db=db, medium=medium)
    out: list[dict] = []
    for row in merged(parts, cols=f"{MADE_AT_SQL} AS made_t, a.id"):
        day = _local_day(row.get("made_t"), zone)
        if out and out[-1]["day"] == day:
            out[-1]["n"] += 1
        else:
            out.append({"day": day, "n": 1})
    return out


#: A derived result's medium in its source's words ("words, made by Listen").
_DERIVED_NOUN = {"image": "a picture", "illustration": "a picture", "video": "a clip",
                 "audio": "a sound", "text": "words", "3d": "a 3D object"}


def derived_of(asset_id: str, *, db: Any = None) -> list[dict]:
    """What okuro derived from this item for its own use (a reading's
    transcript, a clip's frame — assets/store DERIVED_TAG + ``meta.derived``),
    oldest first: ``[{id, kind, way, label, url, made_at}]``. Read from the
    scope's store — inside an isolation also normal okuro's (what it derived
    from its own result, read through); never shown in Made itself."""
    from okuro.assets import store
    from okuro.extensions.isolation import normal_store

    here = db or store.get_db()
    rows = []
    for d in (here, normal_store(here)):
        if d is None:
            continue
        rows += [(d, dict(r)) for r in d.fetchall(
            "SELECT a.id, a.created_at FROM assets a WHERE a.id IN "
            "(SELECT asset_id FROM asset_tags WHERE tag = ?) "
            "AND json_extract(a.meta, '$.derived.from') = ? ORDER BY a.created_at, a.id",
            (DERIVED_TAG, str(asset_id)))]
    if len({id(d) for d, _ in rows}) > 1:
        rows.sort(key=lambda x: (str(x[1]["created_at"] or ""), x[1]["id"]))
    out = []
    for d, r in rows:
        row = store.get_asset(r["id"], db=d)
        if not row:
            continue
        way = str(((row.get("meta") or {}).get("derived") or {}).get("way") or "")
        noun = _DERIVED_NOUN.get(row["kind"], "a result")
        if way.startswith("module:"):
            mod = way.split(":", 1)[1]
            label = f"{noun}, made by {ABILITY_NAMES.get(mod) or _module_label(mod) or mod}"
        else:
            label = row.get("title") or noun       # its own words ("a frame of the clip")
        out.append({"id": row["id"], "kind": _kind_of(row), "way": way, "label": label,
                    "url": f"/api/assets/media/{row['id']}/file",
                    "made_at": row.get("created_at")})
    return out


def delete_made(asset_ids: list[str], *, db: Any = None) -> list[str]:
    """Remove selected results from Made, persistently across source rescans.

    Keep the source files and asset rows for existing uses in Studio/chat.
    All Made views share the exclusion, and folder membership is removed in
    the same transaction. Unknown/already removed ids are harmless. Inside
    an isolation, an id that is normal okuro's result (read through) refuses
    the whole call (isolation.ReadOnlyNormal, naming them) — nothing is removed.
    """
    from okuro.assets import store

    db = db or store.get_db()
    store.refuse_if_normal(asset_ids, db)
    gone = []
    with db.write():
        for chunk in _chunks(list(dict.fromkeys(str(i) for i in asset_ids if i))):
            marks = ",".join("?" for _ in chunk)
            rows = db.fetchall(
                f"SELECT a.id FROM assets a WHERE a.id IN ({marks}) AND {_MADE}", tuple(chunk))
            for row in rows:
                aid = row["id"]
                db.execute("UPDATE assets SET meta = json_set(COALESCE(meta, '{}'), "
                           "'$.made_deleted_at', strftime('%Y-%m-%dT%H:%M:%SZ','now')) WHERE id = ?", (aid,))
                db.execute("DELETE FROM made_folder_items WHERE asset_id = ?", (aid,))
                gone.append(aid)
    return gone


def _file_details(row: dict) -> dict:
    """Facts of the actual output file, only when opening its detail card.

    Listings use stored facts and never open files. Missing/unsupported files
    keep their known fields; dimensions are never inferred from recipe settings.
    """
    from okuro.assets import store

    out = {k: row.get(k) for k in ("byte_size", "width", "height")}
    path = store.resolve_file(row)
    out["file_type"] = Path(row.get("rel_path") or row.get("abs_path") or "").suffix.lstrip(".").upper() or None
    if path is None:
        return out
    try:
        out["byte_size"] = path.stat().st_size
        if row["kind"] in ("image", "illustration"):
            from PIL import Image

            with Image.open(path) as im:
                out["width"], out["height"] = im.size
        elif row["kind"] == "video" and not (out["width"] and out["height"]):
            from okuro.media.review_aid.measure import probe

            info = probe(path)
            out["width"], out["height"] = info.get("width"), info.get("height")
    except (OSError, ValueError, RuntimeError, SubprocessError):
        pass
    return out


def get_made(asset_id: str, *, db: Any = None, text_limit: int = 4000) -> Optional[dict]:
    """One item, plus the written text for a Text item. Inside an isolation,
    normal okuro's result is read through (marked read-only)."""
    from okuro.assets import store
    from okuro.extensions.isolation import normal_store
    from okuro.media.made_scope import mark

    row = store.get_asset(asset_id, db=db)
    if (not row or (row.get("meta") or {}).get("made_deleted_at")
            or row["kind"] not in ("image", "illustration", "video", "audio", "text", "3d")):
        return None
    here = db or store.get_db()
    if normal_store(here) is not None and not here.fetchone(
            "SELECT 1 FROM assets WHERE id = ?", (str(asset_id),)):
        mark(row)
    out = _with_folders(_with_set_links([item(row)], db), here)[0]
    out.update(_file_details(row))
    if row["kind"] == "text":
        p = store.resolve_file(row)
        try:
            out["text"] = p.read_text(encoding="utf-8", errors="replace")[:text_limit] if p else ""
        except OSError:
            out["text"] = ""
    return out


__all__ = ["ABILITY_NAMES", "COMPARE_IN", "FILTERS", "MEDIA", "TEST_TAG", "NOT_DELETED", "delete_made", "derived_of", "display_name", "is_test_render", "comfy_output_dirs", "count", "counts", "get_made",
           "MADE_AT_SQL", "compare_group", "day_runs", "item", "items_of", "join_compare", "list_made",
           "media_counts",
           "merged", "views",
           "model_words_of", "picks",
           "set_group",
           "set_groups", "set_links",
           "short_name",
           "sync_comfy_outputs", "sync_sources", "tweak_group"]
