# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: ROLE EDGES OF A STUDIO MAKER (okuro-studio v2 S3e). A Maker node may be
#          given Things "as" roles by ROLE EDGES in the flow doc —
#          ``{id, from: {node, handle?}, to: {node}, use_as, focus?}`` (no port:
#          roles are compiled into ports). This module turns a Maker's role
#          edges into the role compiler's request (media/use_as_compile), fills
#          the compiled Maker words' read slots ``{{step N: FIELD}}`` from what
#          the read steps answered, and says what a role Maker's take was made
#          from (its input hash). An edge whose ``use_as`` is null is ignored —
#          as every run ignores it (studio_plan.wires keeps port wires only).
#          Engine gaps (2026-11-24): a handle the main reading does not hold,
#          or a typed property "lens:<word>", is read ON DEMAND by its own
#          lens (G1, G2: studio_reader.property_lens); an edge's ``words`` (the
#          person's edit of a property) replace what okuro read (G5); a
#          ``last_frame`` edge from a film is that film's last frame as a
#          picture (G7: studio_readable.last_frame_of). A property he typed
#          himself (use_as OWN) is no role: it enters as its own line of words,
#          "<his word>: <what okuro read>" (owner G2 "A": own_edges / own_lines).
#          Pure apart from reading the scope's stored readings.
# index: role_edges · OWN / own_edges / own_lines · has_roles · stored_reading · held /
#        missing_fields · source_of
#        (LAST_FRAME / LENS / _said / _last_frame) · js_trim / maker_words
#        (THE Maker words, byte for byte with the page) / words_of · compile_request ·
#        SLOT / fill_slots / reading_field ·
#        plan_signature · role_hash
# AGENT_HEADER_END -->
"""A Maker's role edges -> the compile request; read slots -> words."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Callable, Optional

from okuro.media import studio_plan as SP


class RoleError(ValueError):
    """A role edge the run cannot use, in plain words (the run parks on it)."""


class PropertyNotFound(RoleError):
    """A property read again on demand that okuro found none of (point 5c): on
    EVERY path that node's step fails with these words — never the whole run
    parked (a failed take, like any other)."""


class ReadingWait(Exception):
    """A property a plain Maker's words need is being read: the run asks again."""


# --- which edges are roles ------------------------------------------------------------------

def role_edges(doc: dict, node_id: str) -> list[dict]:
    """The ROLE edges into ``node_id`` that say what they are used as — in
    the doc's order. ``use_as`` null (not asked yet) and a port wire are not
    role edges. A ``to.port`` an older S2-b doc still carries is ignored:
    roles are compiled into ports."""
    from okuro.media import use_as as U

    out = []
    for e in doc.get("edges") or []:
        if not isinstance(e, dict) or not isinstance(e.get("from"), dict) \
                or not isinstance(e.get("to"), dict):
            continue
        if e["to"].get("node") != node_id:
            continue
        if e.get("use_as") is None or U.canonical(e["use_as"]) is None:
            continue
        out.append(e)
    return out


#: the ``use_as`` of a property he typed himself (owner decision G2 "A",
#: 2026-11-24, memory e8b844ad): no "use as" role of the catalogue — it enters
#: the Maker as ITS OWN LINE of words, ``<his word>: <what okuro read>``, by
#: words, on every model; his word stays visible in what the model is sent.
OWN = "own"
OWN_LINE = "{word}: {text}"


def own_edges(doc: dict, node_id: str) -> list[dict]:
    """The edges into ``node_id`` of properties he typed himself (``use_as``
    :data:`OWN`, handle ``lens:<his word>``) — in the doc's order."""
    return [e for e in doc.get("edges") or []
            if isinstance(e, dict) and isinstance(e.get("from"), dict)
            and isinstance(e.get("to"), dict) and e["to"].get("node") == node_id
            and e.get("use_as") == OWN and str(e["from"].get("handle") or "").startswith(LENS)
            and str(e["from"]["handle"])[len(LENS):].strip()]


def has_roles(doc: dict, node_id: str) -> bool:
    """Does the Maker take something through catalogue ROLE edges (its plan is
    compiled)? A property he typed himself (:data:`OWN`) is words, not a role:
    alone it keeps the Maker on the plain path (its knobs, its camera, a score's
    film), where :func:`own_lines` joins its words (point 5d)."""
    return bool(role_edges(doc, node_id))


def own_lines(doc: dict, edges: list[dict], reading: Callable[..., Optional[dict]]
              ) -> Optional[list[str]]:
    """The words lines of the properties he typed (G2 "A"): one
    :data:`OWN_LINE` per edge, his word then what okuro read for it — or his
    edit of it (G5) — on one line; read on demand like any property
    (:func:`source_of`). None while a reading is not there. :class:`RoleError`
    as :func:`source_of`."""
    lines = []
    for e in edges:
        src = source_of(doc, e, reading)
        if src.get("waiting"):
            return None
        ref = src["reading"]
        text = ref.get("words") or reading_field({"id": ref["id"]}, f"handle:{ref['handle']}")
        word = " ".join(str(e["from"]["handle"])[len(LENS):].split())
        text = " ".join(str(text or "").split())
        if text:
            lines.append(OWN_LINE.format(word=word, text=text))
    return lines


# --- what a source Thing gives ---------------------------------------------------------------

def _words(text: str) -> str:
    return str(text).replace("\r\n", "\n").strip()


def _content_sha(asset: Optional[str], text: Optional[str]) -> Optional[str]:
    """The reader's cache key of a Thing (studio_reader: sha256 of the
    picture's bytes / of the words)."""
    if text:
        return hashlib.sha256(_words(text).encode("utf-8")).hexdigest()
    from okuro.assets import store

    row = store.get_asset(str(asset)) if asset else None
    path = store.resolve_file(row) if row else None
    if path is None:
        return None
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


#: how many recent readings a read step's time is the median of
READ_PAST_MAX = 20


def read_estimate(kind: str, *, db: Any = None) -> Optional[dict]:
    """MEASURED seconds a reading of a ``kind`` Thing takes here: the median
    of the reader's own time (``ms``) over its last :data:`READ_PAST_MAX` done
    readings of that kind in the scope's store — ``{seconds, basis: "past",
    n}``, or None when none was ever timed."""
    import statistics

    from okuro.extensions.isolation import scoped_db

    d = db or scoped_db()
    try:
        rows = d.fetchall("SELECT ms FROM studio_readings WHERE thing = ? AND state = 'done' "
                          "AND ms IS NOT NULL ORDER BY updated_at DESC LIMIT ?",
                          (str(kind), READ_PAST_MAX))
    except Exception:  # noqa: BLE001 — no readings table in this store: never timed
        return None
    ms = [float(dict(r)["ms"]) for r in rows if dict(r).get("ms") is not None]
    if not ms:
        return None
    return {"seconds": round(statistics.median(ms) / 1000.0, 1), "basis": "past", "n": len(ms)}


def stored_reading(asset: Optional[str] = None, text: Optional[str] = None, *,
                   lens: Optional[dict] = None, db: Any = None) -> Optional[dict]:
    """The Thing's STORED main reading (no lens, no focus), done — the newest
    of any reader version — from the scope's own store, or None. With
    ``lens`` (a property read on demand, studio_reader.property_lens): that
    lens's stored reading instead. Never asks a reader: a run reads only when
    no reading is stored (studio_reader.read)."""
    from okuro.extensions.isolation import scoped_db
    from okuro.media.studio_reader import lens_key

    d = db or scoped_db()
    key = lens_key(lens) if lens else ""
    try:
        if asset:
            row = d.fetchone("SELECT * FROM studio_readings WHERE asset_id = ? AND lens = ? "
                             "AND focus_key = '' AND state = 'done' "
                             "ORDER BY updated_at DESC LIMIT 1", (str(asset), key))
            if row:
                return dict(row)
        sha = _content_sha(asset, text)
        if sha is None:
            return None
        row = d.fetchone("SELECT * FROM studio_readings WHERE content_sha = ? AND lens = ? "
                         "AND focus_key = '' AND state = 'done' "
                         "ORDER BY updated_at DESC LIMIT 1", (sha, key))
    except Exception:  # noqa: BLE001 — no readings table in this store: none
        return None
    return dict(row) if row else None


def thing_of_node(node: dict) -> tuple[Optional[str], Optional[str]]:
    """``(asset, text)`` a source node gives: a Thing (its picture or typed
    words), a words node, an input node."""
    kind = node.get("kind")
    if kind == "thing":
        t = node.get("thing") or {}
        asset = (t.get("asset") or {}).get("id") if isinstance(t.get("asset"), dict) else None
        text = t.get("text") if isinstance(t.get("text"), str) and t["text"].strip() else None
        return asset, text
    if kind == "prompt":
        text = node.get("text")
        return None, (text if isinstance(text, str) and text.strip() else None)
    if kind == "input":
        return (node.get("asset") or {}).get("id"), None
    return None, None


#: what a run says when a role's source cannot be used (it parks, for the person)
NO_SOURCE = "something this step uses is no longer in the flow"
EMPTY_SOURCE = "something this step uses has nothing in it yet"
MAKER_SOURCE = ("this step is given another step's result as a part — that does not work yet; "
                "give it something okuro read")
#: a property read on demand that is not in the Thing (gap G1)
NOT_FOUND = ("okuro looked for the {name} in {thing} again and found none — connect one that "
             "has it, or take this connection away")
NOT_A_CLIP = "only a film has a last frame — connect a film, or a Film node that made one"
NO_FRAME = "okuro could not take the last frame of the film ({why})"

#: the handle of a film's LAST FRAME (gap G7): a picture, the next Film's start
LAST_FRAME = "last_frame"
#: the handle prefix of a property typed with "+ Property" (gap G2; the page's
#: studio-reader-api.ts handleKey: a lens's handle is "lens:<name>")
LENS = "lens:"
#: the longest edited property text an edge carries (gap G5)
MAX_SAID = 2000


def _handles(reading: dict) -> list[dict]:
    """A reading's handles — a stored row keeps them as JSON text; an answer
    that names only its id is read from the store, where the compile reads it
    too (use_as_compile.thing_of)."""
    got = reading.get("handles")
    if got is None and reading.get("id"):
        from okuro.extensions.isolation import scoped_db

        try:
            row = scoped_db().fetchone("SELECT handles FROM studio_readings WHERE id = ?",
                                       (str(reading["id"]),))
        except Exception:  # noqa: BLE001 — no readings table in this store: none
            row = None
        got = dict(row).get("handles") if row else None
    if isinstance(got, str):
        try:
            got = json.loads(got)
        except ValueError:
            got = []
    return [h for h in got or [] if isinstance(h, dict)]


def held(reading: dict, handle: str) -> Optional[str]:
    """The name of the handle of ``reading`` that holds the edge's ``handle``
    — "description", a handle of that name (any case) or of an alias (a role
    reading "Person" takes "People", use_as_compile.READ_ALIASES), a word
    that names one ("lighting" is Light; a typed "lens:<word>" too) — or None:
    the reading does not hold it (the reader picked 1-5 of 12)."""
    from okuro.media.studio_reader import PICTURE, vocab_name
    from okuro.media.use_as_compile import field_handles

    want = str(handle).strip()
    if want.lower() == "description":
        return "description"
    if want.startswith(LENS):
        want = want[len(LENS):].strip()
    want = vocab_name(reading.get("thing") or PICTURE, want) or want
    names = {str(h.get("name") or "").casefold(): h.get("name") for h in _handles(reading)}
    for name in field_handles(f"handle:{want}"):
        if name.casefold() in names:
            return names[name.casefold()]
    return None


def missing_fields(reading: dict, fields) -> list[str]:
    """The handle names of the read-step ``fields`` (``handle:<Name>``) that
    ``reading`` holds no peek for — each is read on demand (gap G1)."""
    return [f.split(":", 1)[1].strip() for f in fields or []
            if str(f).startswith("handle:") and not reading_field(reading, f)]


def _said(edge: dict, node: Optional[dict] = None) -> dict:
    """The property text the person edited (gap G5, point 5b): ``{words}`` —
    sent instead of what okuro read — or {}. Its home is the SOURCE's property
    (``node.said[<handle>]``, editable before anything is connected); every
    edge from it carries it (``edge.words``, the page writes both at once) —
    the edge's wins, the source's fills an edge written without it."""
    w = edge.get("words")
    if not isinstance(w, str) or not w.strip():
        mine = (node or {}).get("said")
        w = mine.get(str(edge["from"].get("handle") or "")) if isinstance(mine, dict) else None
    if not isinstance(w, str) or not w.strip():
        return {}
    if len(w) > MAX_SAID:
        raise RoleError(f"the changed text of a property holds at most {MAX_SAID} characters")
    return {"words": w.strip()}


def _is_clip(asset: Optional[str]) -> bool:
    from okuro.assets import store

    row = store.get_asset(str(asset)) if asset else None
    return bool(row) and row.get("kind") == "video"


def _kept_frame(clip: str) -> Optional[str]:
    """A clip's last frame taken before, else None — what a run's stale check
    and its estimate look at: they never cut one."""
    from okuro.media.studio_readable import last_frame_of

    return last_frame_of(clip, cut=False)


def _last_frame(doc: dict, node: dict, frame: Optional[Callable[[str], Optional[str]]],
                results: Optional[dict]) -> dict:
    """The role ``from`` of a film's LAST FRAME (gap G7): ``{asset}`` — the
    picture THE frame path cut from the source's clip (a film source, or a
    Maker's chosen film) — or ``{waiting}`` while it is not there."""
    if node.get("kind") == "module":
        got = (results or {}).get(node.get("id")) or {}
        if not got.get("asset"):
            raise RoleError(EMPTY_SOURCE)
        clip = got["asset"]
    else:
        clip, _text = thing_of_node(node)
    if not _is_clip(clip):
        raise RoleError(NOT_A_CLIP)
    from okuro.media.studio_readable import CannotDerive

    try:
        pic = (frame or _kept_frame)(clip)
    except CannotDerive as exc:
        raise RoleError(NO_FRAME.format(why=exc)) from exc
    return {"asset": pic} if pic else {"waiting": True}


def source_of(doc: dict, edge: dict, reading: Callable[..., Optional[dict]], *,
              frame: Optional[Callable[[str], Optional[str]]] = None,
              results: Optional[dict] = None) -> dict:
    """The compile role's ``from`` for one edge: ``{asset}`` (a picture given
    whole), ``{text}`` (typed words given whole) or ``{reading: {id, handle,
    words?}}`` (a handle — or "description" — of the Thing's reading; ``words``
    = the person's edit, G5). ``reading(asset=, text=, lens=)`` answers the
    Thing's done reading — with ``lens``, that property read on demand — or
    None (not read yet: the caller waits). A handle the main reading does not
    hold is read ON DEMAND (G1), as is a typed property "lens:<word>" (G2): one
    rule, studio_reader.property_lens. ``"last_frame"`` (G7): the source's
    film's last frame as a picture — ``frame(clip)`` cuts it (default: one cut
    before only); ``results`` = each Maker's chosen result
    (studio_runs.results_of). :class:`RoleError` for a source the run cannot
    use."""
    node = next((n for n in doc.get("nodes") or [] if n.get("id") == edge["from"].get("node")),
                None)
    if node is None:
        raise RoleError(NO_SOURCE)
    handle = edge["from"].get("handle")
    if handle == LAST_FRAME:
        return _last_frame(doc, node, frame, results)
    if node.get("kind") == "module":
        raise RoleError(MAKER_SOURCE)
    asset, text = thing_of_node(node)
    if not asset and not text:
        raise RoleError(EMPTY_SOURCE)
    if not handle:
        return {"asset": asset} if asset else {"text": text}
    said = _said(edge, node)
    got = reading(asset=asset, text=None if asset else text)
    if got is None:
        return {"waiting": True}
    name = held(got, str(handle))
    if name is not None:
        return {"reading": {"id": got["id"], "handle": name, **said}}
    # G1 / G2: the property is not in the main reading — read it on demand
    from okuro.media import studio_reader as SRD

    kind = got.get("thing") or SRD.PICTURE
    want = str(handle).strip()
    lens = SRD.property_lens(kind, want[len(LENS):] if want.startswith(LENS) else want)
    more = reading(asset=asset, text=None if asset else text, lens=lens)
    if more is None:
        return {"waiting": True}
    peek = next((h.get("peek") for h in _handles(more)
                 if str(h.get("name") or "").casefold() == lens["name"].casefold()), None)
    if not peek or not SRD.property_found(kind, lens["name"], peek):
        thing = "the picture" if kind == SRD.PICTURE else "the words"
        raise PropertyNotFound(NOT_FOUND.format(name=lens["name"].lower(), thing=thing))
    return {"reading": {"id": more["id"], "handle": lens["name"], **said}}


#: the page's trim of a Maker's words (JS String.prototype.trim), byte for
#: byte — one rule with a plain step's typed words (studio_plan.js_trim)
js_trim = SP.js_trim


def maker_words(doc: dict, pal: list[dict], node: dict) -> str:
    """THE words of a Maker (contract S3e/S3d, byte for byte with the page,
    which sends the same string to /translate): ``node.text``, then the text
    of every Words node wired into the Maker's TEXT ports, in edge order;
    each part trimmed (JS trim), empty parts dropped, joined with a newline."""
    parts = [node.get("text")]
    text_ports = {p["port"] for p in SP.ports_of(pal, node) if p.get("media") == "text"}
    for e in SP.wires(doc):
        if e.get("to") != node.get("id") or e.get("port") not in text_ports:
            continue
        src = next((n for n in doc.get("nodes") or [] if n.get("id") == e.get("from")), None)
        if src is not None and src.get("kind") == "prompt":
            parts.append(src.get("text"))
    return "\n".join(t for t in (js_trim(p) for p in parts if isinstance(p, str)) if t)


def words_of(doc: dict, pal: list[dict], node: dict, text_of: Callable[[str], str],
             results: Optional[dict]) -> tuple[str, dict]:
    """The Maker's words (:func:`maker_words`) and the file port wires it also
    has (``{port: asset}``) — what the role plan does not fill, the wires do."""
    values, _missing = SP.inputs_of(doc, pal, node["id"], results=results)
    files = {port: v["asset"] for port, v in values.items()
             if v.get("media") != "text" and v.get("asset")}
    return maker_words(doc, pal, node), files


def compile_request(doc: dict, node: dict, edges: list[dict], sources: list[dict],
                    words: str, *, lines: Optional[list[str]] = None) -> dict:
    """The compile request of a Maker (use_as_compile.compile_roles kwargs):
    its Module, the pinned engine, quality, the person's words, one role per
    edge (``use_as``, ``from``, ``focus``), and the lines of the properties he
    typed himself (``lines``, :func:`own_lines` — each its own line)."""
    roles = []
    for e, src in zip(edges, sources):
        role: dict = {"use_as": e["use_as"], "from": src}
        focus = e.get("focus")
        if isinstance(focus, dict) and str(focus.get("text") or "").strip():
            role["focus"] = {"text": str(focus["text"]).strip()}
        roles.append(role)
    req: dict = {"maker": node.get("module"), "roles": roles,
                 "quality": node.get("quality") or "quick"}
    if isinstance(node.get("engine"), str) and node["engine"]:
        req["engine"] = node["engine"]
    if words:
        req["words"] = words
    if lines:
        req["lines"] = list(lines)
    return req


# --- read slots in the Maker's words --------------------------------------------------------------

#: a read slot of the compiled words (use_as_compile.READ_SLOT)
SLOT = re.compile(r"\{\{step (\d+): ([^}]+)\}\}")


def reading_field(reading: dict, field: str) -> str:
    """One output field of a reading: ``description``, or ``handle:<Name>``
    (that handle's peek — else an alias's: "People" holds the person,
    use_as_compile.READ_ALIASES; '' when the reading has neither)."""
    from okuro.media.use_as_compile import field_handles

    if field == "description":
        return " ".join(str(reading.get("description") or "").split())
    for name in field_handles(field):
        for h in _handles(reading):
            if str(h.get("name") or "").lower() == name.lower():
                return " ".join(str(h.get("peek") or "").split())
    return ""


def fill_slots(words: str, readings: dict) -> str:
    """The Maker's words with every ``{{step N: FIELD}}`` filled from the
    reading step N answered (``readings``: {N: reading}). A line whose slot
    the reading cannot fill (no such handle) is left out — never sent as an
    empty ``<role>:``."""
    out = []
    for line in str(words or "").split("\n"):
        empty = False

        def fill(m: "re.Match") -> str:
            nonlocal empty
            got = reading_field(readings.get(int(m.group(1))) or {}, m.group(2).strip())
            if not got:
                empty = True
            return got

        filled = SLOT.sub(fill, line)
        if not empty and filled.strip():
            out.append(filled)
    return "\n".join(out)


# --- what a role Maker's take was made from ---------------------------------------------------------

def plan_signature(plan: list[dict]) -> list[dict]:
    """The compiled plan without its display words (``note``): what runs."""
    return [{k: v for k, v in s.items() if k not in ("note",)} for s in plan or []]


def role_hash(request: dict, plan: list[dict], files: dict,
              parts: Optional[dict] = None) -> str:
    """The input hash of a role Maker's take: the compile request (its role
    edges as roles: use_as, the sources — readings by id and handle — and
    their focus; the person's words, quality, the pinned engine), the
    compiled plan, the file wires it also takes, and the node's own parts
    (studio_runs.node_parts: knobs, camera — counted only when it has some,
    so a take made before they were sent keeps its hash). A change to any of
    them makes the take stale."""
    record = {"request": request, "plan": plan_signature(plan),
              "files": dict(sorted((files or {}).items()))}
    if parts:
        record["parts"] = parts
    raw = json.dumps(record, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


__all__ = ["EMPTY_SOURCE", "LAST_FRAME", "LENS", "MAKER_SOURCE", "MAX_SAID", "NOT_A_CLIP",
           "NOT_FOUND", "NO_FRAME", "NO_SOURCE", "OWN", "OWN_LINE", "PropertyNotFound",
           "ReadingWait", "RoleError", "SLOT",
           "compile_request", "own_edges", "own_lines",
           "fill_slots", "has_roles", "held", "js_trim", "maker_words", "missing_fields",
           "plan_signature", "reading_field", "role_edges",
           "role_hash", "source_of", "stored_reading", "thing_of_node", "words_of"]
