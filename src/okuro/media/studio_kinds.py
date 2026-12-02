# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: THE STUDIO KINDS TABLE (okuro Studio rebuild, slice S1 §2; plan
#          artifact "Studio S1 — contract slice design") — the one home of what
#          each Studio node kind is: its group, what it makes, its outputs, and
#          per MODEL the inputs that model takes (owner Q6 A: inputs follow the
#          chosen model). Served at GET /api/make/studio/kinds; the page draws
#          every node's dots from it and the request builder
#          (media/studio_request) checks every wire against it.
#          Inputs per model, in display order: (1) the PORTS of the model's
#          Module — reference ports left out (they are reached through the
#          property inputs), an optional file port only when the model takes
#          that medium (picture-in rule, make.engine_takes); (2) the PROPERTY
#          inputs character / clothing / scene / lighting / angle — each ONLY
#          when use_as_coverage.coverage(module, model)[role].how is exact or
#          two_step; a property that is words-only for the model has no input:
#          it goes into the Text input as its own line (owner D1 A); (3)
#          Studio's own inputs: Combine's numbered films and sounds, Music's
#          Film (studio_plan.STUDIO_INPUTS). Kind -> Modules is read from the
#          Module's node word (the mode registry's, modes.node_word), never from
#          a Module id: on today's Modules it is exactly the design's table, and
#          a Module a Try adds joins its kind with no code change. A model two
#          Modules of one kind list goes to the first of them.
#          QUALITY (owner 2026-11-25, "flow wide default, node override"): per
#          maker kind `picks` = Make's pick for Quick and for Best (the quality
#          ladder of the kind's first Module that has one) — a NEW node stores
#          the pick of the FLOW's quality (first_ready); per model `best` = what
#          Best changes for it, in one line, from its live Recipe (the settings,
#          the picture size and the words rewrite Make runs at each quality),
#          or BEST_SAME when nothing differs.
# index: TYPES / ITEM_TYPES / PROPERTY_TYPES / OWN / MEDIUM_TYPE / TYPE_MEDIUM ·
#        PROPERTIES (key, use_as, label, meaning, reader handle) · KINDS (the 14 kinds) ·
#        KIND_OF_NODE · NO_MODEL · port_key / port_accepts / port_words ·
#        outputs_of / source_outputs · model_inputs · BEST_SAME / best_words · kinds (pure:
#        rows + modules -> table) · table (live, cached) · forget · find_kind / find_model /
#        input_of / first_ready
# AGENT_HEADER_END -->
"""The Studio kinds table: what each node kind is, and per model what it takes."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Optional

log = logging.getLogger("okuro.media.studio_kinds")

# --- the types a wire carries (rebuild plan §0.1) ------------------------------------------

#: Items: what a node holds or makes.
ITEM_TYPES = ("image", "film", "sound", "text", "3d", "mask", "depth")
#: Properties: one aspect of an item, an output of its own (owner Q1 C).
PROPERTY_TYPES = ("character", "clothing", "lighting", "scene", "angle", "motion")
#: A property word he typed himself ("energy", owner Q10 B): output ``own:<word>``.
OWN = "own"
TYPES = (*ITEM_TYPES, *PROPERTY_TYPES, OWN)
#: Made's medium -> the type a wire carries, and back.
MEDIUM_TYPE = {"image": "image", "video": "film", "audio": "sound", "text": "text",
               "3d": "3d", "mask": "mask", "depth": "depth"}
TYPE_MEDIUM = {t: m for m, t in MEDIUM_TYPE.items()}

#: The property inputs and outputs, in the design's input order: the key, the
#: "use as" role it enters a maker as (media/use_as), the owner's word, what it
#: means, and the reader's handle that holds it (studio_reader.VOCAB).
PROPERTIES: tuple[tuple[str, str, str, str, str], ...] = (
    ("character", "person", "Character", "Who appears", "Person"),
    ("clothing", "outfit", "Clothing", "What they wear", "Clothes"),
    ("scene", "place", "Scene", "Where it happens", "Place"),
    ("lighting", "light", "Lighting", "How it is lit", "Light"),
    ("angle", "framing", "Angle", "Where the camera sits", "Framing"),
)
ROLE_OF = {p[0]: p[1] for p in PROPERTIES}
LABEL_OF = {p[0]: p[2] for p in PROPERTIES}
HANDLE_OF = {p[0]: p[4] for p in PROPERTIES}
#: The order a picture's property OUTPUTS are listed in (design §2 Outputs).
PICTURE_OUTPUTS = ("character", "clothing", "lighting", "scene", "angle")

#: The output of a film's last picture (it goes into a start or end picture).
LAST_FRAME = "last_frame"
#: The output of the item itself.
ITEM = "item"

#: What a kind with no model says (owner D2 A: shown, never hidden).
NO_MODEL = "No model for this yet"

#: The 14 kinds (design §1), in the Nodes panel's order: id, label, group, makes.
KINDS: tuple[tuple[str, str, Optional[str], Optional[str]], ...] = (
    ("source", "Source", None, None),
    ("image", "Image", "make", "image"),
    ("film", "Film", "make", "film"),
    ("speech", "Speech", "make", "sound"),
    ("music", "Music", "make", "sound"),
    ("sound", "Sound", "make", "sound"),
    ("text", "Text", "write", "text"),
    ("describe", "Describe", "write", "text"),
    ("upscale", "Upscale", "finish", "image"),
    ("combine", "Combine", "finish", "film"),
    ("transcribe", "Transcribe", "finish", "text"),
    ("shape", "3D object", "finish", "3d"),
    ("depth", "Depth", "finish", "depth"),
    ("cutout", "Cut out", "finish", "mask"),
)
KIND_IDS = tuple(k[0] for k in KINDS)
#: The kinds a node MAKES with a model (a source holds an item; a Text node holds his words).
MAKER_KINDS = tuple(k[0] for k in KINDS if k[0] not in ("source", "text"))
#: Quick and Best (studio_doc.QUALITIES): what a flow and a node run at.
QUALITIES = ("quick", "best")

#: The node word a Module is (ai_models.modes.node_word) -> its kind.
KIND_OF_NODE = {"Image": "image", "Film": "film", "Speech": "speech", "Music": "music",
                "Text": "text", "Describe": "describe", "Upscale": "upscale",
                "Transcribe": "transcribe", "3D object": "shape", "Depth": "depth",
                "Cut out": "cutout"}

#: Combine: Studio's own node, made on the CPU (studio_plan.COMBINE); its one model.
COMBINE_MODEL = {"id": "ffmpeg", "name": "FFmpeg"}
#: The Text node's first model, its default (owner, as in his prototype's KINDS.text):
#: his own words — no Module, no input, never run. The Write Module's models follow
#: (a rewrite: words in, words out).
WRITTEN = {"id": "written", "name": "Written by you"}


# --- one input ---------------------------------------------------------------------------

def port_key(port: str, kind: str) -> str:
    """The input key of a Module port (design §2: text -> text; image -> image,
    or start on Film; end_image -> end; mask -> mask; audio -> sound, or voice
    on Speech; video -> film; a numbered video_n / audio_n -> film_n / sound_n)."""
    if port == "image":
        return "start" if kind == "film" else "image"
    if port == "audio":
        return "voice" if kind == "speech" else "sound"
    head, _, n = port.rpartition("_")
    if n.isdigit() and head in ("video", "audio"):
        return f"{'film' if head == 'video' else 'sound'}_{n}"
    return {"text": "text", "end_image": "end", "mask": "mask", "video": "film"}.get(port, port)


def port_accepts(media: str) -> list[str]:
    """The types a port of ``media`` takes: words take words, every property and
    his own words (each a line, owner D1 A); a picture port also takes a mask or
    a depth map (stored as pictures — the run's own rule, studio_plan.feeds)."""
    if media == "text":
        return ["text", *PROPERTY_TYPES, OWN]
    if media == "image":
        return ["image", "mask", "depth"]
    return [MEDIUM_TYPE.get(media, media)]


#: A port in plain words by what its Module DOES — the mode registry's variant
#: ("edit"), a generic one's by its output too ("generic:image"), else by what it
#: MAKES ("video") — by port, then by medium. Moved from the page (studio-model.ts
#: PORT_WORDS, 2026-11-24): the page never names an input itself.
PORT_WORDS: dict[str, dict[str, tuple[str, str]]] = {
    "video": {"image": ("Start frame", "The picture that moves"),
              "end_image": ("End frame", "Where it ends"), "text": ("Text", "How it moves")},
    "generic:image": {"image": ("Image", "The picture to start from"),
                      "text": ("Text", "What to make")},
    "edit": {"image": ("Image", "The picture to change"), "text": ("Text", "What to change")},
    "inpaint": {"image": ("Image", "The picture to change"), "mask": ("Mask", "Where to change"),
                "text": ("Text", "What to paint")},
    "music": {"text": ("Text", "The music you want")},
    "speech": {"audio": ("Voice", "The voice it speaks with")},
}
GENERIC_WORDS: dict[str, tuple[str, str]] = {
    "text": ("Text", "What it works from"), "image": ("Image", "The picture it uses"),
    "audio": ("Sound", "The sound it uses"), "video": ("Film", "The clip it uses"),
    "mask": ("Mask", "Where it works"), "end_image": ("End frame", "Where it ends"),
    "3d": ("3D object", "The 3D object it uses"), "depth": ("Depth", "The depth map it uses"),
}
#: A port the run READS into the step's words (a music Module's Film).
READS_WORDS = ("Film", "The music is made for it: as long as it, about what it shows")


def port_words(variants: list[str], output: Optional[str], port: str, media: str) -> tuple[str, str]:
    """``(label, meaning)`` of a port: by what its Module does, else generic."""
    for words in [*(PORT_WORDS.get(f"{v}:{output}") or PORT_WORDS.get(v) for v in variants or []),
                  PORT_WORDS.get(output or "")]:
        got = (words or {}).get(port) or (words or {}).get(media)
        if got:
            return got
    return GENERIC_WORDS.get(port) or GENERIC_WORDS.get(media) or (port, "")


def _numbered_words(base: str, n: int) -> tuple[str, str]:
    """Combine's numbered input in plain words: "Film 2 · plays after Film 1";
    Sound 1 starts at 0:00 (owner rule A)."""
    word = "Sound" if base == "sound" else "Film"
    if base == "sound" and n == 1:
        return f"{word} 1", "Starts at 0:00, mixed with the films' own sound"
    return f"{word} {n}", "Plays first" if n == 1 else f"Plays after {word} {n - 1}"


def _input(key: str, label: str, meaning: str, accepts: list[str], required: bool,
           enters: dict, how: str, **extra) -> dict:
    return {"key": key, "label": label, "meaning": meaning, "accepts": list(accepts),
            "required": bool(required), "enters": dict(enters), "how": how, **extra}


#: The roles a property input carries: a port with one of these is reached through it.
_PROPERTY_ROLES = frozenset(ROLE_OF.values())


def _hidden_port(port: str, spec: dict) -> bool:
    """A reference port (``ref_*``, ``roles``) or a port of a property's role: the
    property inputs reach it (the compiler puts a picture in it)."""
    if port.startswith("ref_") or spec.get("roles"):
        return True
    return spec.get("role") in _PROPERTY_ROLES


def model_inputs(kind: str, mod: dict, takes: list[str], cov: Optional[dict],
                 variants: list[str], output: Optional[str]) -> list[dict]:
    """The inputs ONE model of Module row ``mod`` takes, in display order (files,
    words, properties, Studio's own). ``takes`` = the media the model takes
    (make.engine_takes); ``cov`` = its coverage ({use_as: badge}) or None."""
    from okuro.media import studio_plan as SP
    from okuro.media.use_as import EXACT, TWO_STEP

    ports = dict(mod.get("ports") or {})
    for port, spec in SP.studio_inputs(variants).items():
        ports.setdefault(port, dict(spec))
    words_optional = "text" in ports and not (ports["text"] or {}).get("required")
    files, words, studio = [], [], []
    for port, spec in ports.items():
        spec = spec or {}
        media = str(spec.get("media") or "")
        if _hidden_port(port, spec):
            continue
        key = port_key(port, kind)
        if spec.get("reads"):
            label, meaning = READS_WORDS
            studio.append(_input(key, label, meaning, port_accepts(media), False, {"port": port},
                                 EXACT, reads=True))
            continue
        if media == "text":
            label, meaning = port_words(variants, output, port, media)
            words.append(_input(key, label, meaning, port_accepts(media), spec.get("required"),
                                {"port": port}, EXACT))
            continue
        if not spec.get("required") and media not in takes:
            continue
        required = bool(spec.get("required")) or (words_optional and media in takes)
        label, meaning = port_words(variants, output, port, media)
        files.append(_input(key, label, meaning, port_accepts(media), required, {"port": port},
                            EXACT))
    props = []
    for key, role, label, meaning, _handle in PROPERTIES:
        how = ((cov or {}).get(role) or {}).get("how")
        if how in (EXACT, TWO_STEP):
            props.append(_input(key, label, meaning, [key, "image"], False, {"role": role}, how))
    return [*files, *words, *props, *studio]


def combine_inputs() -> list[dict]:
    """Combine's numbered inputs, in order: the films (the first required), then
    the sounds (studio_plan.COMBINE_PORTS: ``video_n`` / ``audio_n``)."""
    from okuro.media import studio_plan as SP
    from okuro.media.use_as import EXACT

    out = []
    for media, count in SP.COMBINE_PORTS:
        base = "film" if media == "video" else "sound"
        for n in range(1, count + 1):
            label, meaning = _numbered_words(base, n)
            out.append(_input(f"{base}_{n}", label, meaning, [MEDIUM_TYPE[media]],
                              (media, n) == (SP.COMBINE_PORTS[0][0], 1),
                              {"port": f"{media}_{n}"}, EXACT))
    return out


# --- outputs -----------------------------------------------------------------------------

def _out(key: str, type_: str, label: str) -> dict:
    return {"key": key, "type": type_, "label": label}


def outputs_of(type_: Optional[str], label: str, *, properties: bool = True) -> list[dict]:
    """The outputs of a node whose item is ``type_`` (design §2 Outputs): a
    picture gives its item and every property; a film its item and its last
    frame (motion: the clip reader, S3); anything else its item.
    ``properties=False``: a MAKER's picture offers no property until S3 reads
    a maker's result (OWNER FIX 2: no dead outputs) — a source's are read today."""
    if not type_:
        return []
    out = [_out(ITEM, type_, label)]
    if type_ == "image" and properties:
        out += [_out(k, k, LABEL_OF[k]) for k in PICTURE_OUTPUTS]
    elif type_ == "film":
        out.append(_out(LAST_FRAME, "image", "Last frame"))
    return out


#: A source's item, as its output is called.
SOURCE_WORDS = {"image": "Image", "film": "Film", "sound": "Sound", "text": "Text",
                "3d": "3D object", "mask": "Mask", "depth": "Depth"}


def source_outputs() -> dict[str, list[dict]]:
    """A source's outputs by the type of the item it holds."""
    return {t: outputs_of(t, SOURCE_WORDS[t]) for t in ITEM_TYPES}


# --- what Best changes ---------------------------------------------------------------------

#: What a model's Best is when its Recipe runs nothing apart from Quick (or it has
#: no Recipe: its runner's own defaults run either way) — owner 2026-11-25: say so.
BEST_SAME = "Best = Quick for this model"
#: How many changes the one line names; the rest are counted ("and 2 more").
BEST_NAMED = 3


def _said(value: Any) -> str:
    """One setting's value in the line: on / off, "default" for none, a number
    as it reads, a long one cut."""
    if isinstance(value, bool):
        return "on" if value else "off"
    if value is None:
        return "default"
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    words = " ".join(str(value).split())
    return words if len(words) <= 24 else f"{words[:23]}…"


def _megapixels(rule: dict) -> Optional[str]:
    area = rule.get("area")
    if not isinstance(area, (int, float)) or isinstance(area, bool) or area <= 0:
        return None
    return f"{round(area / 1_000_000, 1):g}"


def best_words(rec: Optional[dict]) -> str:
    """What Best changes for ONE model, in one line, from its live Recipe —
    what Make runs at each quality: the settings (recipes.run_settings), the
    picture size (recipe_graph.size_rule_for) and the words' rewrite
    (recipe_graph's quality block). "Best = steps 30 (Quick 20)"; nothing apart
    (or no Recipe): :data:`BEST_SAME`."""
    from okuro.ai_models import recipes as R
    from okuro.inference import recipe_graph as RG

    quick, best = R.run_settings(rec, "quick"), R.run_settings(rec, "best")
    changes = [f"{key.replace('_', ' ')} {_said(best.get(key))} (Quick {_said(quick.get(key))})"
               for key in [*best, *(k for k in quick if k not in best)]
               if quick.get(key) != best.get(key)]
    size = (rec or {}).get("size_rule")
    if isinstance(size, dict):
        sq, sb = RG.size_rule_for(size, "quick"), RG.size_rule_for(size, "best")
        if sq != sb:
            mq, mb = _megapixels(sq), _megapixels(sb)
            changes.append(f"picture {mb} MP (Quick {mq} MP)" if mq and mb and mq != mb
                           else "other picture sizes")
    rewrite = ((rec or {}).get("prompt") or {}).get("rewrite")
    if isinstance(rewrite, dict) and RG._rewrite_spec(rewrite, "quick") != RG._rewrite_spec(rewrite, "best"):
        changes.append("its words rewritten another way")
    if not changes:
        return BEST_SAME
    more = len(changes) - BEST_NAMED
    return f"Best = {', '.join(changes[:BEST_NAMED])}" + (f" and {more} more" if more > 0 else "")


# --- the table ---------------------------------------------------------------------------

def kinds(rows: list[dict], modules: dict[str, dict], *,
          models_of: Callable[[dict, str], tuple[list[dict], list[dict]]],
          takes_of: Callable[[str, str], list[str]],
          coverage_of: Callable[[str, str], Optional[dict]],
          best_of: Optional[Callable[[str, str], Optional[str]]] = None) -> dict:
    """THE table from the ability map's rows (Module order) and the live Module
    rows — pure, the data callbacks given: ``models_of(row, module)`` ->
    ``(ready chips, waiting chips)`` (ready ones Make's Best pick first; a chip
    Make picks for a quality lists it in ``picks``); ``takes_of(module, model)``;
    ``coverage_of(module, model)``; ``best_of(module, model)`` -> what Best
    changes for it (:func:`best_words`), None: unknown (no ``best`` is said)."""
    from okuro.ai_models.modes import node_word, variants as variants_of

    mods_of: dict[str, list[tuple[dict, dict]]] = {k: [] for k in KIND_IDS}
    for row in rows or []:
        mod = modules.get(row.get("id"))
        if not mod:
            continue
        kind = KIND_OF_NODE.get(node_word(mod.get("modes") or []) or "")
        if kind:
            mods_of[kind].append((row, mod))
    out = []
    for kid, label, group, makes in KINDS:
        entry: dict[str, Any] = {"id": kid, "label": label, "group": group, "makes": makes}
        if kid == "source":
            entry.update(outputs=[], outputs_by=source_outputs(), models=[])
            out.append(entry)
            continue
        # a maker's picture: its item only until S3 (OWNER FIX 2); a film keeps its last frame
        entry["outputs"] = outputs_of(makes, label, properties=False)
        models: list[dict] = []
        seen: set = set()
        # Make's pick per quality: of the kind's first Module that picks one (a new node's model)
        picks: dict[str, Optional[str]] = {q: None for q in QUALITIES}
        if kid == "combine":
            from okuro.media.studio_plan import COMBINE

            models.append({**COMBINE_MODEL, "module": COMBINE, "inputs": combine_inputs()})
        if kid == "text":
            models.append({**WRITTEN, "module": None, "inputs": []})     # first: the default
        for row, mod in mods_of[kid]:
            ready, waiting = models_of(row, mod["id"])
            variants = variants_of(mod.get("modes") or [])
            output = (mod.get("output") or {}).get("type")
            for chip, wait in [*((c, False) for c in ready), *((c, True) for c in waiting)]:
                for q in (chip.get("picks") or ()) if not wait else ():
                    if q in picks and picks[q] is None:
                        picks[q] = chip["id"]
                if chip["id"] in seen:
                    continue                  # listed by an earlier Module of this kind
                seen.add(chip["id"])
                takes = list(chip.get("takes") or takes_of(mod["id"], chip["id"]))
                best = best_of(mod["id"], chip["id"]) if best_of is not None else None
                models.append({"id": chip["id"], "name": chip.get("name") or chip["id"],
                               "module": mod["id"], **({"waiting": True} if wait else {}),
                               **({"best": best} if best else {}),
                               "inputs": model_inputs(kid, mod, takes,
                                                      coverage_of(mod["id"], chip["id"]),
                                                      variants, output)})
        # ready models first (a new node stores the first of them), then those waiting
        models.sort(key=lambda m: bool(m.get("waiting")))
        entry["models"] = models
        if kid in MAKER_KINDS:
            entry["picks"] = picks            # a Text node starts "Written by you" (owner)
        if not models:
            entry["says"] = NO_MODEL
        out.append(entry)
    return {"kinds": out}


def _live_models(amap: dict, modules: dict[str, dict]
                 ) -> Callable[[dict, str], tuple[list[dict], list[dict]]]:
    """Make's own chips of a Module (make.models_of, as GET /api/make lists them):
    the ready ones with Make's BEST pick first (OWNER FIX 4, S1 review), each
    chip Make picks for a quality saying so in ``picks`` — the quality ladder's
    Quick and Best: a new node of the kind stores the pick of its flow's quality
    (owner 2026-11-25) — and those waiting for room on the graphics card."""
    from okuro.media import make

    dm = make.data_modules()

    def chips(row: dict, module: str) -> tuple[list[dict], list[dict]]:
        _runnable, cloud = make.makes_now(module, row, dm=dm)
        takes = lambda eng, m=module: make.engine_takes(m, eng, modules.get(m))  # noqa: E731
        ready = make.models_of(row, cloud=cloud, takes=takes)
        pick: dict[str, Optional[str]] = {}
        for q in QUALITIES:
            try:
                pick[q] = make.choose_engine(module, q, amap)
            except Exception:  # noqa: BLE001 — no pick: the row's order
                pick[q] = None
        for c in ready:
            mine = [q for q in QUALITIES if pick[q] == c["id"]]
            if mine:
                c["picks"] = mine
        ready.sort(key=lambda c: c["id"] != pick["best"])      # Make's Best pick first (stable)
        return ready, make.models_of(row, status="waiting", takes=takes)

    return chips


def _best(module: str, model: str) -> Optional[str]:
    """What Best changes for a model, from its live Recipe (None: unreadable)."""
    from okuro.ai_models import recipes as R

    try:
        return best_words(R.recipe_for(module, None, model))
    except Exception as exc:  # noqa: BLE001 — hidden or unreadable: nothing is said
        log.debug("Best of %s/%s unreadable: %s", module, model, exc)
        return None


def _coverage(module: str, model: str) -> Optional[dict]:
    from okuro.media import use_as_coverage as C

    try:
        return C.coverage(module, model)
    except Exception as exc:  # noqa: BLE001 — hidden or unreadable: no property input
        log.debug("coverage of %s/%s unreadable: %s", module, model, exc)
        return None


#: The live table is built at most this often per scope and ability snapshot
#: (coverage reads every model's Recipe); a stored coverage row shows within it.
TTL_S = 30.0
_cache: dict = {}
_lock = threading.Lock()


def table(amap: Optional[dict] = None, *, clock: Callable[[], float] = time.monotonic) -> dict:
    """The live kinds table — the scope's cached ability snapshot (built by its
    own Make queue) and the live Modules; cached :data:`TTL_S` per scope."""
    from okuro.ai_models import recipes as R
    from okuro.extensions.isolation import scope_name

    from okuro.media import make

    key = None
    if amap is None:
        from okuro.ai_models import ability_snapshot

        # the snapshot is rebuilt when a Recipe, Module, engine or bench moved: a new
        # snapshot is a new table at once, the same one is served from the cache
        amap = ability_snapshot.snapshot(build=make.QUEUE._map)
        key = (scope_name(), id(amap))
    now = clock()
    if key is not None:
        with _lock:
            hit = _cache.get(key)
            if hit is not None and hit[2] is amap and now - hit[0] < TTL_S:
                return hit[1]

    modules = {m["id"]: m for m in R.list_modules(status=R.LIVE)}
    got = kinds(amap.get("abilities") or [], modules, models_of=_live_models(amap, modules),
                takes_of=lambda module, eng: sorted(make.engine_takes(module, eng, modules.get(module))),
                coverage_of=_coverage, best_of=_best)
    if key is not None:
        with _lock:
            if len(_cache) > 64:
                _cache.clear()
            _cache[key] = (now, got, amap)
    return got


def forget() -> None:
    """Test seam: the live table's cache, emptied."""
    with _lock:
        _cache.clear()


# --- reading the table -------------------------------------------------------------------

def find_kind(tbl: dict, kind: Optional[str]) -> Optional[dict]:
    return next((k for k in (tbl or {}).get("kinds") or [] if k["id"] == kind), None)


def find_model(tbl: dict, kind: Optional[str], model: Optional[str]) -> Optional[dict]:
    k = find_kind(tbl, kind)
    return next((m for m in (k or {}).get("models") or [] if m["id"] == model), None)


def input_of(model: Optional[dict], key: Optional[str]) -> Optional[dict]:
    return next((i for i in (model or {}).get("inputs") or [] if i["key"] == key), None)


def first_ready(tbl: dict, kind: str, quality: Optional[str] = None) -> Optional[dict]:
    """The model a new node of ``kind`` stores at creation: Make's pick for
    ``quality`` (the flow's, owner 2026-11-25) when it is ready, else the first
    ready one (no quality: the first ready one — Make's Best pick)."""
    entry = find_kind(tbl, kind) or {}
    ready = [m for m in entry.get("models") or [] if not m.get("waiting")]
    pick = (entry.get("picks") or {}).get(quality) if quality else None
    return next((m for m in ready if m["id"] == pick), None) or next(iter(ready), None)


__all__ = ["BEST_NAMED", "BEST_SAME", "WRITTEN", "COMBINE_MODEL", "HANDLE_OF", "ITEM", "ITEM_TYPES", "KINDS",
           "KIND_IDS", "KIND_OF_NODE", "LABEL_OF", "LAST_FRAME", "MAKER_KINDS", "MEDIUM_TYPE", "NO_MODEL", "OWN",
           "PROPERTIES", "PROPERTY_TYPES", "QUALITIES", "ROLE_OF", "TTL_S", "TYPES", "TYPE_MEDIUM", "best_words",
           "combine_inputs",
           "find_kind", "find_model", "first_ready", "forget", "input_of", "kinds",
           "model_inputs", "outputs_of", "port_accepts", "port_key", "port_words",
           "source_outputs", "table"]
