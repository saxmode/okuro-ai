# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: WHAT THE STUDIO READER CAN READ, derived from the live palette (C2 G3):
#          the reader's own engines read a picture and words; ANY other kind is
#          readable when there is a way from it to one of those — the shortest
#          path over (1) what a file of that kind holds that okuro takes out
#          without a model (CONTAINS: a clip's frame is a picture) and (2) every
#          runnable Module whose only required port takes that kind (its output
#          is the next kind: a Module that takes a sound and gives words turns a
#          sound into words). No Module, port or engine is named here: a new
#          Module that makes words or pictures from a kind makes that kind
#          readable with no code change; a kind with no way stays unreadable,
#          and says why. The same step rule (step_of) gives a person's Make its
#          chain (way_through, draw-first, owner 2026-11-19): a Module whose modes
#          cannot run what was given runs the best way to it first (media/make).
#          A path is RUN for a reading (derive): a frame is taken
#          from the middle of a clip, a Module step is one Make of that Module
#          on the file — an earlier result of the same Module from the same
#          file is reused. Every result made this way is DERIVED (D10 = B,
#          owner 2026-11-08): marked as it is stored (assets/store.deriving:
#          ``{for: reading, from, way}``), kept and reused, shown on its source
#          (media/made.derived_of), never in Made as the user's work.
# index: DERIVED_FOR / marker / derived_result / FRAME_WAY / LAST_FRAME_WAY / frame_asset (THE
#        frame path: middle or last frame, derived) · last_frame_of (a clip's last frame:
#        a next shot's start, a Studio "Last frame" connection) · CONTAINS / reads_directly /
#        reader_kind ·
#        step_of (THE step rule, runs-aware) · ways_from / way_key / way_through (a Make's
#        chain, studio-goals' twin) · chain_modes (the same rule per MODE: coverage) ·
#        chain_says / needs_says / no_chain_says / not_ready_says ·
#        path_to_words · reads_as (THE
#        reader kind of a medium: the Thing's and the page's) · readable ·
#        via_of / says_for · class CannotDerive · class MakePort (the seam) · derive ·
#        file_sha (streamed)
# AGENT_HEADER_END -->
"""What the Studio reader can read: a picture, words, or any kind with a way to them."""

from __future__ import annotations

import hashlib
import logging
import time
from collections import deque
from pathlib import Path
from typing import Iterable, Optional

from okuro.media import studio_plan as SP

log = logging.getLogger("okuro.media.studio_readable")

#: What a file of one medium holds that okuro takes out WITHOUT a model —
#: ``(what, the medium it is)``: a clip's frame is a picture.
CONTAINS: dict[str, tuple[tuple[str, str], ...]] = {"video": (("frame", "image"),)}
#: The longest way the reader takes to reach a picture or words.
MAX_STEPS = 3
#: How long a reading waits for one Module step's make (a transcript).
MAKE_WAIT_S = 900.0
MAKE_POLL_S = 1.0
#: What a medium is called in a sentence.
_NOUN = {"video": "a clip", "audio": "a sound", "3d": "a 3D object", "text": "words",
         "image": "a picture"}


def reads_directly(media: Optional[str]) -> bool:
    """Read as it is: words, or a picture by any name (a mask, a depth map)."""
    return media == "text" or SP.feeds(media, "image")


def reader_kind(media: Optional[str]) -> Optional[str]:
    """The reader's own kind for a medium it reads as it is (studio_reader's
    PICTURE / WORDS), else None."""
    if media == "text":
        return "words"
    return "picture" if SP.feeds(media, "image") else None


def step_of(entry: dict, media: str, *, words: bool) -> Optional[dict]:
    """The step a palette entry is when a way hands it ``media`` — THE step
    rule, the twin of lib/studio-goals.ts stepOf (tests/fixtures/studio/
    chain_ways.json holds both to the same cases). Fed on a port the medium
    feeds (studio_plan.feeds), a required port first; its other required
    ports may only take WORDS, and only when ``words`` (a person's request
    brings words, the reader has none); and when the entry says what its
    modes run (``runs``, picture_in.module_runs) one of them runs exactly
    that — words alone for a words port, else the one file the port takes:
    Shape's words port is declared, but its one mode needs a picture. None:
    it cannot take it here, or it makes nothing a step passes on."""
    if not entry.get("output"):
        return None
    inputs = entry.get("inputs") or []
    ordered = [p for p in inputs if p.get("required")] + [p for p in inputs if not p.get("required")]
    port = next((p for p in ordered if SP.feeds(media, p.get("media"))), None)
    if port is None:
        return None
    rest = [p for p in inputs if p.get("required") and p["port"] != port["port"]]
    if any(p.get("media") != "text" for p in rest) or (rest and not words):
        return None
    runs = entry.get("runs")
    if runs is not None:
        want = [] if port.get("media") == "text" else [port.get("media")]
        if want not in [list(r) for r in runs]:
            return None
    return {"via": "module", "module": entry["module"], "name": entry.get("name"),
            "port": port["port"], "from": media, "to": entry["output"],
            "words": [p["port"] for p in rest], "ready": bool(entry.get("runnable")),
            "says": entry.get("message")}


def _module_steps(media: str, palette: Iterable[dict]) -> list[dict]:
    """Every runnable Module the reader can hand ``media`` on its only required
    port (nothing else must be given: the reader has no words) — :func:`step_of`."""
    out = []
    for e in palette:
        if not e.get("runnable"):
            continue
        s = step_of(e, media, words=False)
        if s is not None:
            out.append(s)
    return out


# --- a person's way to a Module (draw-first chain, owner 2026-11-19) -------------------

def ways_from(start: str, palette: Iterable[dict], *, words: bool = True,
              max_steps: int = MAX_STEPS) -> list[list[dict]]:
    """Every way of Module steps from ``start`` (:func:`step_of`, ready or not):
    at most ``max_steps``, no medium twice (the start included — a way never
    gives back what it was given). The twin of studio-goals.ts waysFrom."""
    palette = list(palette)
    out: list[list[dict]] = []

    def walk(media: str, steps: list[dict], seen: set) -> None:
        if len(steps) >= max_steps:
            return
        for e in palette:
            s = step_of(e, media, words=words)
            if s is None or s["to"] in seen:
                continue
            way = steps + [s]
            out.append(way)
            walk(s["to"], way, seen | {s["to"]})

    walk(start, [], {start})
    return out


def way_key(way: list[dict], palette: Iterable[dict]) -> tuple:
    """How two ways compare (studio-goals.ts wayKey): every step ready first,
    then the fewest steps, the fewest not ready, the fewest that need words
    added, then the palette's order."""
    at = {e["module"]: i for i, e in enumerate(palette)}
    late = sum(1 for s in way if not s["ready"])
    return (1 if late else 0, len(way), late, sum(1 for s in way if s["words"]),
            *(at.get(s["module"], len(at)) for s in way))


def way_through(start: str, module: str, palette: Iterable[dict], *,
                words: bool = True) -> Optional[list[dict]]:
    """The best way from ``start`` whose LAST step is ``module`` — what a Make
    of ``module`` runs first when its modes cannot run what was given (Shape
    from words: Draw, then Shape). ``[module's step]`` alone = it runs it as it
    is. None = no way here (a way that would give back the start — Listen
    from words through Speak — is none)."""
    palette = list(palette)
    ways = [w for w in ways_from(start, palette, words=words) if w[-1]["module"] == module]
    return min(ways, key=lambda w: way_key(w, palette)) if ways else None


def chain_modes(rows: Iterable[dict], *, live: Optional[set] = None) -> dict[str, list[str]]:
    """THE chain rule asked per MODE — the one place a mode counts as served by
    a chain (the declared ``modules.chains`` data it replaces was retired,
    migration 271): every registry mode that takes words alone, served by no
    row's own modes, that Make's chain makes — a way from words (``ways_from``,
    the rule ``make.chain_plan`` runs) of two steps or more, every step able to
    run (``live``: the Module ids that can run now; None = every row), ending
    in a Module whose modes run no words alone and which makes the mode's
    output. ``{mode: [module ids of the way]}`` — Shape makes a 3D object from
    words through Draw: ``{"t23d": ["draw", "shape"]}``. ``rows`` = Module rows
    (recipes.list_modules). Nothing names a Module or a mode."""
    from okuro.ai_models import modes as M
    from okuro.media import picture_in

    rows = list(rows)
    pal = SP.palette_of([{"id": r.get("id"), "name": r.get("label") or r.get("name"),
                          "ports": r.get("ports") or {}, "output": (r.get("output") or {}).get("type"),
                          "runnable": live is None or r.get("id") in live,
                          "runs": picture_in.module_runs(r)} for r in rows])
    served = {m for r in rows for m in [*(r.get("modes") or []), *(r.get("when_modes") or {})]}
    ways = [w for w in ways_from("text", pal) if len(w) >= 2 and all(s["ready"] for s in w)]
    out: dict[str, list[str]] = {}
    for mid in M.mode_ids():
        spec = M.get(mid)
        if spec is None or mid in served or list(spec.inputs) != ["text"]:
            continue
        fit = [w for w in ways if w[-1]["to"] == spec.output]
        if fit:
            out[mid] = [s["module"] for s in min(fit, key=lambda w: way_key(w, pal))]
    return out


def _the(media: Optional[str]) -> str:
    return f"the {SP.MEDIA_WORD.get(media or '', media or 'result')}"


def chain_says(start: str, way: list[dict]) -> str:
    """The one plain line a chain is said in (studio-goals.ts chainSays): "okuro
    makes a picture from your words first, then Shape makes the 3D object" —
    the Module asked for is named (Upscale's picture from a picture reads as
    one), the steps before it by what they make."""
    before, last = way[:-1], way[-1]
    head = (f"okuro makes {SP._said(before[0]['to'])} from your "
            f"{SP.MEDIA_WORD.get(start, start)} first")
    return (head + "".join(f", then {SP._said(s['to'])}" for s in before[1:])
            + f", then {last.get('name') or last['module']} makes {_the(last['to'])}")


def needs_says(name: str, needs: list[str]) -> str:
    """What a Module needs, as a noun phrase: "a picture", "a picture and a mask"."""
    return " and ".join(SP._said(m) for m in needs) or "something to start from"


def no_chain_says(name: str, needs: list[str], start: str) -> str:
    """No way at all from what was given to what the Module needs."""
    what = needs_says(name, needs)
    return (f"{name} needs {what}, and nothing here makes "
            f"{'one' if len(needs) == 1 else 'them'} from your {SP.MEDIA_WORD.get(start, start)} yet.")


def not_ready_says(name: str, needs: list[str], start: str, way: list[dict]) -> str:
    """A way exists, but a step of it cannot run now: which, and why (its readiness words)."""
    late = next(s for s in way if not s["ready"])
    why = f": {late['says']}" if late.get("says") else ""
    return (f"{name} needs {needs_says(name, needs)}. okuro would make "
            f"{'it' if len(needs) == 1 else 'them'} from your {SP.MEDIA_WORD.get(start, start)} first, "
            f"but {late.get('name') or late['module']} is not ready{why}")


def path_to_words(media: Optional[str], palette: Iterable[dict]) -> Optional[list[dict]]:
    """The shortest way from ``media`` to what the reader reads (a picture or
    words): ``[]`` = read as it is; a list of steps ``{via: "frame" | "module",
    from, to[, module, name, port]}``; None = no way here. Ties: what the file
    holds first, then palette order."""
    if not media:
        return None
    from okuro.ai_models.recipes import store_kind

    # what the reader is handed is a FILE: a combined result ("audio+video")
    # is its carrier's file (recipes.store_kind), a mask or depth map a picture
    media = store_kind(media)
    if reads_directly(media):
        return []
    palette = list(palette)
    seen = {media}
    queue: deque = deque([(media, [])])
    while queue:
        at, steps = queue.popleft()
        if len(steps) >= MAX_STEPS:
            continue
        nxt = [{"via": what, "from": at, "to": to} for what, to in CONTAINS.get(at, ())]
        nxt += _module_steps(at, palette)
        for s in nxt:
            way = steps + [s]
            if reads_directly(s["to"]):
                return way
            if s["to"] not in seen:
                seen.add(s["to"])
                queue.append((s["to"], way))
    return None


def reads_as(media: Optional[str], palette: Iterable[dict] = ()) -> Optional[str]:
    """THE rule for which reader a file of ``media`` needs: ``"picture"`` or
    ``"words"`` (studio_reader's PICTURE / WORDS), None = no way here. Read as it
    is -> its own kind; else the kind its shortest way (:func:`path_to_words`)
    ends in — a clip through its frame is a picture, a sound a Module writes
    down is words. The reader's Thing (studio_reader._thing) and the page
    (GET /api/make/handles ``reads_as``: the Thing's reader, the drag-start
    pre-load) both follow it, so they cannot disagree. A medium read as it is
    needs no palette."""
    way = path_to_words(media, palette)
    if way is None:
        return None
    if not way:
        from okuro.ai_models.recipes import store_kind

        return reader_kind(store_kind(media))
    return reader_kind(way[-1]["to"])


def readable(palette: Iterable[dict], media: Iterable[str]) -> dict:
    """``{medium: steps | None}`` for every medium asked — what the coverage
    reports."""
    palette = list(palette)
    return {m: path_to_words(m, palette) for m in media}


def via_of(steps: list[dict]) -> str:
    """A path in short words, kept with the reading ("frame", "module:<id>")."""
    return ">".join(s["via"] if s["via"] != "module" else f"module:{s['module']}"
                    for s in steps)


def unreadable_says(media: Optional[str]) -> str:
    noun = _NOUN.get(media or "", f"a {media}" if media else "this item")
    return (f"{noun} cannot be read here yet — no Module on this computer turns it into "
            "a picture or words")


def says_for(steps: list[dict]) -> str:
    """What a reading says while its way runs."""
    s = steps[0]
    if s["via"] == "frame":
        return "taking a frame of the clip…"
    return f"{s.get('name') or s['module']} turns it into {_NOUN.get(s['to'], s['to'])} first…"


def file_sha(path: Path) -> str:
    """sha256 of a file, read in pieces (a clip may be large)."""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class CannotDerive(RuntimeError):
    """A way that could not be run now (no frame decoded, the make failed)."""


#: What a derived result is FOR (assets/store meta.derived.for) — D10 = B,
#: owner 2026-11-08: a result okuro made to read a Thing is kept and reused,
#: shown on its source, never in Made as the user's work.
DERIVED_FOR = "reading"


def marker(source: str, way: str, for_: str = DERIVED_FOR) -> dict:
    """The derived marker of a result made for reading ``source`` by ``way``
    (a step's short words: "frame", "module:<id>") — or for another use
    (``for_``: a film's next shot starts from a clip's last frame)."""
    return {"for": str(for_), "from": str(source), "way": str(way)}


def derived_result(source: str, way: str) -> Optional[str]:
    """The newest result already derived from ``source`` by ``way`` — found by
    its marker, in the scope's stores (an isolation's own first), or None."""
    from okuro.ai_models import run_results
    from okuro.assets.store import DERIVED_TAG

    rows = run_results.query(
        "SELECT id, created_at FROM assets WHERE id IN "
        "(SELECT asset_id FROM asset_tags WHERE tag = ?) "
        "AND json_extract(meta, '$.derived.from') = ? AND json_extract(meta, '$.derived.way') = ? "
        "ORDER BY created_at DESC LIMIT 1",
        (DERIVED_TAG, str(source), str(way)), among=run_results.readable(None))
    return rows[0]["id"] if rows else None


class MakePort:
    """How a Module step runs: one Make of the Module on the file (the scope's
    queue — inside an isolation its own), or an earlier result of it."""

    def earlier(self, module: str, asset_id: str, output: str) -> Optional[str]:
        """An item this Module already made from this file: Make's own record
        of every result (``meta.recipe.from_asset`` + ``meta.recipe.ability``,
        make.recipe_of — whatever runner made it), or a runner's own
        ``meta.from_asset``."""
        from okuro.ai_models import run_results
        from okuro.ai_models.recipes import store_kind

        kind = store_kind(output)              # a mask / depth map is kept as a picture
        rows = run_results.query(
            "SELECT id, created_at FROM assets WHERE kind = ? "
            "AND (json_extract(meta, '$.recipe.from_asset') = ? "
            "OR json_extract(meta, '$.from_asset') = ?) "
            "AND json_extract(meta, '$.recipe.ability') = ? ORDER BY created_at DESC LIMIT 1",
            (kind, str(asset_id), str(asset_id), str(module)), among=run_results.readable(None))
        return rows[0]["id"] if rows else None

    def make(self, module: str, port: str, asset_id: str) -> str:
        """Make it now, FROM this file (``from_asset``: Make records it on the
        result, so :meth:`earlier` finds it next time) and FOR reading it
        (``derived``: marked as it is stored, never in Made), and wait; the
        item made."""
        from okuro.media import make

        job = make.QUEUE.submit(ability=module, words="", settings={port: asset_id},
                                from_asset=asset_id,
                                derived=marker(asset_id, f"module:{module}"))
        deadline = time.monotonic() + MAKE_WAIT_S
        while time.monotonic() < deadline:
            got = make.QUEUE.get(job.id)
            if got is not None and got.state == make.DONE and got.asset_ids:
                return got.asset_ids[0]
            if got is None or got.state in (make.FAILED, make.CANCELLED):
                raise CannotDerive(f"{module} could not make it: "
                                   f"{getattr(got, 'error', None) or 'it stopped'}")
            time.sleep(MAKE_POLL_S)
        raise CannotDerive(f"{module} did not finish in time")


#: the way a clip's frame is made (CONTAINS)
FRAME_WAY = "frame"
#: the way a clip's LAST frame is made (Film plan A2: the next shot starts from it)
LAST_FRAME_WAY = "last_frame"


def frame_asset(path: Path, asset_id: str, *, way: str = FRAME_WAY, last: bool = False,
                for_: str = DERIVED_FOR, title: str = "a frame of the clip",
                folder: str = "reader") -> str:
    """THE frame path: one frame of a clip — the middle one, or with ``last``
    its last — as a DERIVED picture (marked as it is stored, ``{for_, from:
    the clip, way}``: kept in the scope's store, reused, never in Made,
    deleted with its clip); its id. A frame taken before by ``way`` is reused."""
    import tempfile

    from okuro.assets import store
    from okuro.media.review_aid import measure

    kept = derived_result(asset_id, way)
    got = store.get_asset(kept) if kept else None
    if got is not None and store.resolve_file(got) is not None:
        return kept
    try:
        with tempfile.TemporaryDirectory() as tmp:
            info = measure.probe(path)
            dur = float(info.get("duration_s") or 0.0)
            # the last frame starts one frame before the end (a seek past it
            # writes nothing; measure.still then tries earlier)
            at = max(0.0, dur - 1.0 / float(info.get("fps") or 25.0)) if last else dur / 2.0
            data = measure.still(path, at, Path(tmp) / "frame.png").read_bytes()
    except Exception as exc:  # noqa: BLE001 — no ffmpeg, an unreadable clip
        raise CannotDerive(f"no frame could be taken from the clip ({exc})") from exc
    with store.deriving(marker(asset_id, way, for_)):
        row = store.register_asset(kind="image", source="studio", folder=folder, data=data,
                                   mime="image/png", title=title,
                                   meta={"from_asset": asset_id})
    return row["id"]


def last_frame_of(clip_asset: str, *, cut: bool = True) -> Optional[str]:
    """A clip's LAST frame as a derived picture — THE frame path
    (:func:`frame_asset`, ``last``), marked as the start of a next shot (the
    film planner's own marking, so one cut serves both): its id. ``cut=False``
    only looks for one taken before — a stale check never cuts — and answers
    None when there is none. :class:`CannotDerive` when the clip's file is gone."""
    from okuro.assets import store

    if not cut:
        kept = derived_result(clip_asset, LAST_FRAME_WAY)
        got = store.get_asset(kept) if kept else None
        return kept if got is not None and store.resolve_file(got) is not None else None
    row = store.get_asset(clip_asset)
    found = store.resolve_file(row) if row else None
    if found is None:
        raise CannotDerive("the clip's file is gone")
    return frame_asset(Path(found), clip_asset, way=LAST_FRAME_WAY, last=True,
                       for_="next_shot", title="the last frame of a shot", folder="shots")


def _frame(path: Path, asset_id: str) -> Path:
    """The middle frame of a clip — a picture derived for reading it (kept in
    the scope's store with its marker, reused, never in Made); its file."""
    from okuro.assets import store

    return Path(store.resolve_file(store.get_asset(frame_asset(path, asset_id))))


def derive(row: dict, path: Path, steps: list[dict], *,
           port: Optional[MakePort] = None) -> tuple[Optional[Path], Optional[str]]:
    """Run a way for a reading: ``(picture file, None)`` or ``(None, words)``."""
    from okuro.assets import store

    port = port or MakePort()
    media, file, asset = _media_of_row(row), Path(path), str(row["id"])
    for s in steps:
        if s["via"] == "frame":
            file, asset, media = _frame(file, asset), None, s["to"]
            continue
        if asset is None:
            raise CannotDerive("this way needs a stored file at every step")
        made = port.earlier(s["module"], asset, s["to"]) or port.make(s["module"], s["port"],
                                                                      asset)
        got = store.get_asset(made)
        found = store.resolve_file(got) if got else None
        if found is None:
            raise CannotDerive(f"what {s.get('name') or s['module']} made is gone")
        file, asset, media = Path(found), made, s["to"]
    if media == "text":
        return None, file.read_bytes().decode("utf-8", errors="replace")
    return file, None


def _media_of_row(row: dict) -> Optional[str]:
    """A store row's medium by its kind (media/file_media)."""
    from okuro.media.file_media import KIND_MEDIA

    return KIND_MEDIA.get(str(row.get("kind") or ""))


__all__ = ["CONTAINS", "CannotDerive", "DERIVED_FOR", "FRAME_WAY", "LAST_FRAME_WAY", "MakePort", "derive",
           "frame_asset", "last_frame_of",
           "derived_result", "file_sha", "marker",
           "path_to_words", "reader_kind", "readable", "reads_as", "reads_directly", "says_for",
           "unreadable_says", "via_of"]
