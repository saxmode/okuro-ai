# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: STUDIO RUN PLANNING (okuro-studio v2 S1-b) — the run rules of a Studio
#          flow, moved from the page to the server: which Module nodes a run
#          makes and in which order, what each node's ports hold, and the Make
#          request of one node. A PORT of web/frontend/src/lib/studio-graph.ts
#          (paletteOf, portsOf, outputOf, feeds, runOrder, upstreamModules,
#          inputsOf, submitBody) with the same semantics — the shared fixture
#          tests/fixtures/studio/flow_plan.json is asserted by pytest AND
#          vitest, so the two copies cannot drift apart silently. Pure: no
#          store, no Make. One addition the page does not need: ``results``
#          (node -> {asset, media}) stands in for B1's ``node.result``, so the
#          server feeds each node from the CHOSEN take of what feeds it
#          (media/studio_runs) — None reads ``node.result`` exactly as the page.
#          wire_rule / wire_problems: the page's wire rules (wireRule) checked
#          again on the server at run start, since the flow store checks types
#          only — one fixture, tests/fixtures/studio/wire_rules.json, holds both
#          copies to the same cases; node_problems: a Module node a run makes
#          that is off the palette or cannot run here now.
#          S3 (one Prompt slot per step): a step's TYPED words (``node.text``,
#          typed_words) are its words, before what is wired into its words port —
#          the same join as a role step's words (studio_roles.maker_words). Before
#          S3 the plain run dropped them ("needs words first" for a step whose
#          only words were typed into it).
#          STUDIO'S OWN NODES AND INPUTS (design v2 §6, studio_abilities — the
#          twin of studioAbilities): COMBINE, a maker no Make Module is (the
#          runner makes it on the CPU, media/studio_combine), with NUMBERED ports
#          (a port takes one wire, so "many, in order" is video_1..video_8 then
#          audio_1..audio_4: named by their medium, the number is the order);
#          and inputs Studio adds to a Make Module by what it DOES (STUDIO_INPUTS:
#          the mode registry's variants of its modes, never its id) that the run
#          turns into what the Module takes — a ``reads`` port is read into the
#          step's words, so it also gives a required words port its words (a
#          music Module's Film: a score for a film, owner 2026-11-24). Make never
#          sees either. No Module id and no Module port name is a key here.
# index: MEDIA_WORD | PlanError | COMBINE / COMBINE_PORTS / STUDIO_INPUTS / studio_inputs /
#        combine_ability / studio_abilities /
#        studio_palette / numbered / reads_ports | palette_of | ports_of | output_of | feeds |
#        WIRE_RULES | wire_rule | wire_problems | NODE_RULES | node_problems |
#        order_edges (wires + role edges from a Maker: gap G7) | run_order |
#        upstream_modules | js_trim | typed_words | inputs_of |
#        submit_body | input_hash
# AGENT_HEADER_END -->
"""Studio run planning: the page's run rules, on the server."""

from __future__ import annotations

import functools
import hashlib
import json
import re
from typing import Any, Callable, Iterable, Optional, Union

#: Pictures by another name: a depth map or a mask is stored as a picture.
PICTURE_OUTPUTS = frozenset({"depth", "mask", "normal"})

#: What a medium is called in a refusal (studio-graph.ts MEDIA_WORD).
MEDIA_WORD = {"text": "words", "image": "picture", "mask": "mask", "depth": "depth map",
              "video": "clip", "audio": "sound", "3d": "3D object"}

Targets = Union[str, Iterable[str]]
Results = Optional[dict]


class PlanError(ValueError):
    """A node's request cannot be built (not a Module node, a required port
    holds nothing yet) — in plain words, as the page says it."""


def _num(value) -> Optional[float]:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


# --- Studio's own nodes and inputs (design v2 §6) -------------------------------------------

#: THE COMBINE NODE (owner Q14 A): many films and many sounds, in order -> one film.
#: Not a Make Module: the flow runner makes it on the CPU (jobs/studio_flow ->
#: media/studio_combine). Its ports are numbered — the number is the order.
COMBINE = "combine"
COMBINE_FILMS = 8
COMBINE_SOUNDS = 4
#: Combine's numbered ports, by MEDIUM: ``<medium>_<n>`` — the films, then the
#: sounds; the first film is required. The run picks them by medium.
COMBINE_PORTS: tuple[tuple[str, int], ...] = (("video", COMBINE_FILMS), ("audio", COMBINE_SOUNDS))
#: Inputs Studio adds to a Make Module, by what the Module DOES — the mode
#: registry's variants of its modes (ai_models.modes.variants), never its id.
#: ``reads``: the run reads the item into the step's words (and a film's length
#: sets the step's length) — Make is never given it. A MUSIC Module takes a
#: film: "if we merge clips, i will also need to be able to make a new score
#: for the merge" (owner 2026-11-24, decision d9c36794). Each port is named by
#: its medium.
STUDIO_INPUTS: tuple[dict, ...] = (
    {"variants": ("music", "song"), "port": "video", "spec": {"media": "video", "reads": True}},
)


def studio_inputs(variants) -> dict:
    """``{port: spec}`` Studio adds to a Module that does ``variants``
    (:data:`STUDIO_INPUTS`); {} for any other."""
    have = set(variants or ())
    return {i["port"]: dict(i["spec"]) for i in STUDIO_INPUTS if have & set(i["variants"])}


def combine_ability() -> dict:
    """Combine as a Module row reads (the twin of studio-graph.ts COMBINE_ABILITY's
    planner part): its numbered ports by medium (:data:`COMBINE_PORTS`), the
    first film required, the other films and every sound optional."""
    first = COMBINE_PORTS[0][0]
    ports: dict = {f"{media}_{n}": {"media": media,
                                    **({"required": True} if (media, n) == (first, 1) else {})}
                   for media, count in COMBINE_PORTS for n in range(1, count + 1)}
    return {"id": COMBINE, "name": "Combine", "runnable": True, "output": "video",
            "ports": ports}


def studio_abilities(abilities: Iterable[dict]) -> list[dict]:
    """The Modules as a Studio flow has them (twin: studio-graph.ts
    studioAbilities): each with the inputs Studio adds to what it does
    (:func:`studio_inputs` of its ``variants``; a port the Module declares
    itself wins), then Combine — unless a Module of that id is listed already."""
    out = []
    for a in abilities or []:
        extra = studio_inputs(a.get("variants"))
        if extra:
            ports = dict(a.get("ports") or {})
            for port, spec in extra.items():
                ports.setdefault(port, dict(spec))
            a = {**a, "ports": ports}
        out.append(a)
    if not any(a.get("id") == COMBINE for a in out):
        out.append(combine_ability())
    return out


def studio_palette(palette: list[dict]) -> list[dict]:
    """:func:`studio_abilities` for a palette already made (:func:`palette_of`):
    the same entries, so a caller holding a palette (studio_runs.flow_palette)
    gets what ``palette_of(studio_abilities(abilities))`` gives."""
    out = []
    for e in palette or []:
        extra = studio_inputs(e.get("variants"))
        if extra:
            have = {p.get("port") for p in e.get("inputs") or []}
            inputs = [*(e.get("inputs") or []),
                      *({"port": port, "media": spec.get("media"), "required": bool(spec.get("required")),
                         **({"reads": True} if spec.get("reads") else {})}
                        for port, spec in extra.items() if port not in have)]
            inputs.sort(key=lambda x: 0 if x["media"] == "text" else 1)
            e = {**e, "inputs": inputs}
        out.append(e)
    if not any(e.get("module") == COMBINE for e in out):
        out += palette_of([combine_ability()])
    return out


def numbered(settings: Optional[dict], base: str) -> list:
    """The items of a node's numbered ports ``<base>_<n>`` in number order — a
    gap (video_1, video_3) is skipped, never filled."""
    found = []
    for key, value in (settings or {}).items():
        head, _, n = str(key).rpartition("_")
        if head == base and n.isdigit() and value:
            found.append((int(n), value))
    return [v for _, v in sorted(found)]


def reads_ports(palette: list[dict], node: dict) -> list[str]:
    """The ports of a node whose item the run reads into its words."""
    return [p["port"] for p in ports_of(palette, node) if p.get("reads")]


def palette_of(abilities: Iterable[dict]) -> list[dict]:
    """The Modules as nodes (paletteOf): every Module GET /api/make lists that
    takes or makes something (ports or an output). Text first among the ports
    (a stable sort, as Array.prototype.sort). A port the run reads into words
    carries ``reads``."""
    out = []
    for a in abilities or []:
        ports = a.get("ports") or {}
        if not a.get("output") and not ports:
            continue
        inputs = [{"port": port, "media": (p or {}).get("media"),
                   "required": bool((p or {}).get("required")),
                   **({"reads": True} if (p or {}).get("reads") else {})}
                  for port, p in ports.items()]
        inputs.sort(key=lambda x: 0 if x["media"] == "text" else 1)
        runnable = bool(a.get("runnable"))
        out.append({"module": a.get("id"), "name": a.get("name"), "inputs": inputs,
                    "output": _either(a.get("output"), None), "runnable": runnable,
                    "message": None if runnable else _either(a.get("message"), a.get("label")),
                    # the file sets its modes run (picture_in.module_runs); None = unknown
                    "runs": a.get("runs"),
                    # what it does (the mode registry's variants): Studio's inputs key on it
                    **({"variants": list(a["variants"])} if a.get("variants") else {}),
                    # the node it is, by what it does (modes.node_word): node_name
                    **({"node": a["node"]} if a.get("node") else {})})
    return out


def _either(value, fallback):
    """JS ``value ?? fallback``: only a missing value (None) falls back."""
    return fallback if value is None else value


def _node(doc: dict, node_id: str) -> Optional[dict]:
    return next((n for n in doc.get("nodes") or [] if n.get("id") == node_id), None)


def _entry(palette: list[dict], node: dict) -> Optional[dict]:
    if node.get("kind") != "module":
        return None
    return next((p for p in palette if p["module"] == node.get("module")), None)


def ports_of(palette: list[dict], node: dict) -> list[dict]:
    """The ports a node takes (prompt and input nodes take none)."""
    entry = _entry(palette, node)
    return entry["inputs"] if entry else []


def output_of(palette: list[dict], node: dict) -> Optional[str]:
    """The medium a node puts out, or None."""
    if node.get("kind") == "prompt":
        return "text"
    if node.get("kind") == "input":
        return (node.get("asset") or {}).get("media") or None
    entry = _entry(palette, node)
    return entry["output"] if entry else None


def feeds(out: Optional[str], port: str) -> bool:
    """Can an output of ``out`` feed a port of ``port``?"""
    if not out:
        return False
    if out == port:
        return True
    return port == "image" and out in PICTURE_OUTPUTS


def wires(doc: dict) -> list[dict]:
    """The port wires of a flow — the only edges a run follows. A HANDLE wire
    (S2-b: ``{from: {node, handle}, to: {node, port}, use_as}``, from a
    Thing's chip into a Module's port) is not one: what it is used as is
    decided later (S3c), and until then no run reads it. Twin of the page's
    ``wires`` (web/frontend/src/lib/studio-graph.ts)."""
    return [e for e in (doc.get("edges") or [])
            if isinstance(e, dict) and isinstance(e.get("from"), str) and isinstance(e.get("to"), str)]


def order_edges(doc: dict) -> list[dict]:
    """What a run puts in order (:func:`run_order`, :func:`upstream_modules`):
    the port wires, plus every ROLE edge whose source is a Module node, as
    ``{id, from, to}`` — a Film given another Film's last frame (gap G7) is
    made after it. The role edges are the runner's own (studio_roles.role_edges:
    one whose ``use_as`` is null feeds no run); one from a source node orders
    nothing. Twin of the page's ``orderEdges`` (web/frontend/src/lib/studio-graph.ts)."""
    from okuro.media.studio_roles import role_edges

    nodes = list(doc.get("nodes") or [])
    modules = {n.get("id") for n in nodes if n.get("kind") == "module"}
    out = list(wires(doc))
    for nid in [n.get("id") for n in nodes]:
        out += [{"id": e.get("id"), "from": e["from"]["node"], "to": nid}
                for e in role_edges(doc, nid) if e["from"].get("node") in modules]
    return out


def _said(media: Optional[str]) -> str:
    """A medium in a sentence: "words", "a picture", "an …" (MEDIA_WORD)."""
    word = MEDIA_WORD.get(media or "", media or "nothing")
    if media == "text" or not media:
        return word
    return f"{'an' if word[:1].lower() in 'aeiou' else 'a'} {word}"


#: The words Maker's variant: the Library's Text card stands for it, so it
#: never makes another node's name ambiguous (twin: studio-graph.ts WORDS_VARIANT).
WORDS_VARIANT = "chat"


def words_maker(entry: Optional[dict]) -> bool:
    """Is this the words Maker the Library's Text card stands for (wordsMaker)?"""
    return WORDS_VARIANT in ((entry or {}).get("variants") or ())


def _squash(s) -> str:
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower())


def node_name(entry: Optional[dict], palette: Iterable[dict]) -> str:
    """A node's name — the SAME on the page and in every refusal (twin:
    studio-graph.ts nodeName): the node it is (``node``, by what it does: the
    mode registry's node_word), else its Module's name; when another node of
    the palette has that name too, the Module's own name follows ("Image ·
    Edit"), unless it says the same thing ("Film", "Cut out"). Decided from
    data only: no Module id is named here."""
    if not entry:
        return "Node"
    word = entry.get("node") or entry.get("name") or ""
    me = entry.get("module") or entry.get("id")
    shared = any((e.get("module") or e.get("id")) != me and not words_maker(e)
                 and (e.get("node") or e.get("name")) == word for e in palette or ())
    name = entry.get("name") or ""
    return word if not shared or _squash(name) == _squash(word) else f"{word} · {name}"


def _called(doc: dict, palette: list[dict], node: dict) -> str:
    """How a refusal names a node: as the page does (:func:`node_name`) —
    with the node id when the flow holds that Module more than once."""
    entry = _entry(palette, node)
    name = node_name(entry, palette) if entry else (node.get("module") or node.get("id"))
    if node.get("kind") == "module" and sum(
            1 for n in doc.get("nodes") or [] if n.get("kind") == "module"
            and n.get("module") == node.get("module")) > 1:
        return f"{name} ({node.get('id')})"
    return str(name)


def _reaches(edges: list[dict], start, goal) -> bool:
    """Does a path of wires lead from ``start`` to ``goal`` (studio-graph.ts
    reaches)?"""
    seen: set = set()
    stack = [start]
    while stack:
        n = stack.pop()
        if n == goal:
            return True
        if n in seen:
            continue
        seen.add(n)
        stack.extend(e.get("to") for e in edges if e.get("from") == n)
    return False


#: The page's wire rules, in the order it checks them (studio-graph.ts
#: WIRE_RULES); tests/fixtures/studio/wire_rules.json holds both copies to the
#: same cases.
WIRE_RULES = ("gone", "self", "no_port", "medium", "loop")


def fits(src: dict, port_media: Optional[str]) -> bool:
    """Does a FILE (an input node) also feed a port of ``port_media`` — one its
    stored pixel facts say it fits (``asset.fits``, media/file_media: a
    two-tone picture fits a mask port)? A fit is the port's question, never
    what the file is (studio-graph.ts fitsPort)."""
    return (src.get("kind") == "input" and bool(port_media)
            and port_media in ((src.get("asset") or {}).get("fits") or []))


def wire_rule(doc: dict, palette: list[dict], wire: dict) -> Optional[str]:
    """Which wire rule a port wire ``{from, to, port}`` breaks (:data:`WIRE_RULES`)
    — None when the page would draw it. The twin of studio-graph.ts
    ``wireRule``: a source with nothing a wire carries (an input with no file,
    a Thing, a Module off the palette) breaks ``medium`` — unless it is a file
    that fits the port (:func:`fits`); a target off the palette has no port
    (``no_port``)."""
    src, to = _node(doc, wire.get("from")), _node(doc, wire.get("to"))
    if src is None or to is None:
        return "gone"
    if src.get("id") == to.get("id"):
        return "self"
    port = next((p for p in ports_of(palette, to) if p["port"] == wire.get("port")), None)
    if port is None:
        return "no_port"
    if not (feeds(output_of(palette, src), port.get("media")) or fits(src, port.get("media"))):
        return "medium"
    if _reaches(wires(doc), to.get("id"), src.get("id")):
        return "loop"
    return None


def _medium_says(doc: dict, palette: list[dict], name: str, port: dict, src: dict) -> str:
    """Why ``src`` cannot feed ``port`` of the node called ``name``."""
    head = f"{name}'s port '{port['port']}'"
    takes = _said(port.get("media")) if port.get("media") else None
    if takes is None:
        return f"{head} names no medium, so nothing can feed it"
    out = output_of(palette, src)
    kind = src.get("kind")
    if out:
        return f"{head} takes {takes}, not {_said(out)}"
    if kind == "input":
        return f"{head} takes {takes}, but the input wired into it has no file yet"
    if kind == "module" and _entry(palette, src) is None:
        return (f"{head} takes {takes}, but {_called(doc, palette, src)} wired into it is "
                "not a live Module here")
    if kind == "module":
        return f"{head} takes {takes}, but {_called(doc, palette, src)} makes nothing a wire carries"
    if kind == "thing":
        return (f"{head} takes {takes}, not something okuro read — that goes onto the step "
                "itself, not into a port")
    return f"{head} takes {takes}, but what is wired into it gives nothing"


def wire_problems(doc: dict, palette: list[dict], nodes: Iterable[str]) -> list[dict]:
    """The saved port wires into ``nodes`` that break a wire rule
    (:func:`wire_rule`, the page's own) — the flow store checks types only, so
    a doc written by another caller (MCP, a copied fixture, a Module retired
    since) reaches a run unchecked. ``[{edge, node, port, ports, rule, says}]``
    in wire order: ``ports`` = the node's real ports, ``says`` names the node,
    the port and its real ports in plain words; ``[]`` = every wire can carry
    what it brings. Decided from the palette only: no Module or port is named
    here."""
    want = set(nodes)
    edges = wires(doc)
    out = []
    for e in edges:
        to = _node(doc, e.get("to"))
        if to is None or to.get("id") not in want:
            continue
        rule = wire_rule(doc, palette, e)
        if rule is None:
            continue
        port = e.get("port")
        ports = [p["port"] for p in ports_of(palette, to)]
        name = _called(doc, palette, to)
        src = _node(doc, e.get("from"))
        if rule == "gone":
            says = f"a wire into {name} comes from a node that is no longer in the flow"
        elif rule == "self":
            says = f"{name} is wired into itself"
        elif rule == "no_port":
            real = f"its ports are {', '.join(ports)}" if ports else "it takes nothing"
            if _entry(palette, to) is None:
                says = f"{name} is not a live Module here, so it has no port '{port}'"
            elif isinstance(port, str) and port:
                says = f"{name} has no port '{port}' — {real}"
            else:
                says = f"a wire into {name} names no port — {real}"
        elif rule == "medium":
            says = _medium_says(doc, palette, name,
                                next(p for p in ports_of(palette, to) if p["port"] == port), src)
        else:
            says = f"{name} is part of a loop of wires — a run cannot put it in order"
        out.append({"edge": e.get("id"), "node": to.get("id"), "port": port, "ports": ports,
                    "rule": rule, "says": says})
    return out


#: Why a Module node a run makes cannot be made here (node_problems).
NODE_RULES = ("not_live", "not_ready")


def node_problems(doc: dict, palette: list[dict], nodes: Iterable[str]) -> list[dict]:
    """The Module nodes among ``nodes`` that cannot be made here: its Module
    is not in the palette (``not_live`` — retired, or never live here) or the
    palette says it cannot run now (``not_ready``, the Make page's own word:
    no ready model). ``[{edge: None, node, port: None, ports, rule, says}]``
    in flow order."""
    want = set(nodes)
    out = []
    for node in doc.get("nodes") or []:
        if node.get("id") not in want or node.get("kind") != "module":
            continue
        entry = _entry(palette, node)
        name = _called(doc, palette, node)
        if entry is None:
            rule, says = "not_live", f"{name} is not a live Module here — okuro cannot make it"
        elif not entry.get("runnable"):
            why = entry.get("message")
            rule, says = "not_ready", f"{name} cannot run here yet" + (f" — {why}" if why else "")
        else:
            continue
        out.append({"edge": None, "node": node.get("id"), "port": None,
                    "ports": [p["port"] for p in (entry or {}).get("inputs") or []],
                    "rule": rule, "says": says})
    return out


def run_order(doc: dict) -> list[str]:
    """Every node, each after everything that feeds it; canvas place (x, then
    y, then the node's index) breaks ties. A node a loop or a wire from a
    missing node holds back is left out, as the page does."""
    nodes = list(doc.get("nodes") or [])
    edges = order_edges(doc)
    pos = {n.get("id"): i for i, n in enumerate(nodes)}

    def place(a: dict, b: dict) -> int:
        # JS: a.x - b.x || a.y - b.y || pos(a) - pos(b) — a missing coordinate
        # gives NaN, which || passes over like a tie
        for key in ("x", "y"):
            ax, bx = _num(a.get(key)), _num(b.get(key))
            if ax is not None and bx is not None and ax != bx:
                return -1 if ax < bx else 1
        return pos[a.get("id")] - pos[b.get("id")]

    left = sorted(nodes, key=functools.cmp_to_key(place))
    done: set = set()
    out: list[str] = []
    while left:
        ready = [n for n in left
                 if all(e.get("to") != n.get("id") or e.get("from") in done for e in edges)]
        if not ready:
            break
        for n in ready:
            done.add(n.get("id"))
            out.append(n.get("id"))
        left = [n for n in left if n.get("id") not in done]
    return out


def _has_result(node: dict, results: Results) -> bool:
    if results is not None:
        return bool(results.get(node.get("id")))
    return bool(node.get("result"))


def upstream_modules(doc: dict, targets: Targets, *, results: Results = None) -> list[str]:
    """The Module nodes a run of ``targets`` makes, in run order: the targets
    and every Module upstream of them that has no result yet. ``"all"`` =
    every Module node. ``results`` (node -> its chosen result) stands in for
    ``node.result``."""
    nodes = list(doc.get("nodes") or [])
    edges = order_edges(doc)
    modules = {n.get("id") for n in nodes if n.get("kind") == "module"}
    want: set = set()
    if targets == "all":
        want = set(modules)
    else:
        asked = list(targets)
        stack = list(asked)
        while stack:
            nid = stack.pop()
            if nid in want or nid not in modules:
                continue
            node = _node(doc, nid)
            if nid in asked or not _has_result(node, results):
                want.add(nid)
                stack.extend(e.get("from") for e in edges if e.get("to") == nid)
    return [nid for nid in run_order(doc) if nid in want]


#: what JS String.prototype.trim strips (WhiteSpace + LineTerminator) — the
#: page trims a step's words with it, so the server does too, byte for byte
#: (Python's str.strip differs: it keeps U+FEFF and strips U+001C..U+001F and
#: U+0085)
_JS_SPACE = ("\t\n\x0b\x0c\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006"
             "\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff")


def js_trim(text: str) -> str:
    return str(text).strip(_JS_SPACE)


def typed_words(node: Optional[dict]) -> str:
    """THE WORDS TYPED INTO A STEP'S PROMPT SLOT (S3): ``node.text``, trimmed
    as the page trims it — "" when there are none. They come FIRST in the
    step's words, before what is wired into its words port (the role step's
    join, studio_roles.maker_words). The page writes none while a wire holds
    the slot: it keeps them aside (``node.typed``, never read here) and gives
    them back when the wire goes, so a wire wins. A step whose words port is
    required is given words by them (inputs_of: not missing)."""
    text = (node or {}).get("text")
    return js_trim(text) if isinstance(text, str) else ""


def inputs_of(doc: dict, palette: list[dict], node_id: str, *,
              results: Results = None) -> tuple[dict, list[str]]:
    """What one node's ports hold right now — ``({port: {media, text?, asset?,
    from}}, [required ports holding nothing])``. A port with no wire, or whose
    source has nothing yet, is absent. A words port with nothing wired is not
    missing when the step has typed words (:func:`typed_words`) or a port the
    run reads into words holds an item (``reads``: a score's film)."""
    values: dict = {}
    missing: list[str] = []
    node = _node(doc, node_id)
    if node is None:
        return values, missing
    edges = wires(doc)
    ports = ports_of(palette, node)
    for p in ports:
        e = next((x for x in edges if x.get("to") == node_id and x.get("port") == p["port"]), None)
        src = _node(doc, e.get("from")) if e else None
        if src is not None:
            kind = src.get("kind")
            text = src.get("text")
            if kind == "prompt" and isinstance(text, str) and text.strip():
                values[p["port"]] = {"media": "text", "text": text.strip(), "from": src["id"]}
            elif kind == "input" and src.get("asset"):
                asset = src["asset"]
                values[p["port"]] = {"media": asset.get("media"), "asset": asset.get("id"),
                                     "from": src["id"]}
            elif kind == "module":
                got = (results or {}).get(src["id"]) if results is not None else src.get("result")
                if got:
                    values[p["port"]] = {"media": got.get("media"), "asset": got.get("asset"),
                                         "from": src["id"]}
    read = any(p.get("reads") and p["port"] in values for p in ports)
    for p in ports:
        if p["port"] not in values and p["required"] \
                and not (p["media"] == "text" and (typed_words(node) or read)):
            missing.append(p["port"])
    return values, missing


def submit_body(doc: dict, palette: list[dict], node_id: str,
                text_of: Callable[[str], str], *, results: Results = None,
                strict: bool = True) -> dict:
    """The Make request of one Module node — ``{words, ability, quality,
    settings?}``: its typed words (:func:`typed_words`), then the words from its
    text ports (one per line, port order), every media port as the Made item id
    it holds. ``text_of(asset)`` turns a text result into its words.
    :class:`PlanError` for a node that is not a Module or (``strict``) a
    required port that holds nothing yet — ``strict=False`` gives the request
    as far as it is there (the estimate times it; media/studio_request says
    what is missing on its own)."""
    node = _node(doc, node_id)
    if node is None or node.get("kind") != "module" or not node.get("module"):
        raise PlanError("not a Module node")
    values, missing = inputs_of(doc, palette, node_id, results=results)
    if missing and strict:
        need = [MEDIA_WORD.get(p["media"], p["media"]) for p in ports_of(palette, node)
                if p["port"] in missing]
        raise PlanError(f"needs {' and '.join(need)} first")
    words = ""
    settings: dict = {}
    for port, v in values.items():
        if v["media"] == "text":
            t = v["text"] if v.get("text") is not None else (
                text_of(v["asset"]) if v.get("asset") else "")
            words = f"{words}\n{t}" if words else t
        elif v.get("asset"):
            settings[port] = v["asset"]
    typed = typed_words(node)
    if typed:
        words = f"{typed}\n{words}" if words else typed
    body: dict = {"words": words, "ability": node["module"],
                  "quality": _either(node.get("quality"), "quick")}
    if settings:
        body["settings"] = settings
    return body


def input_hash(body: dict, seed: Optional[int] = None) -> str:
    """The sha256 of what a node's request runs on: its Module, quality,
    words and port settings (the CHOSEN takes upstream, as Made item ids) —
    a seed only when the flow pins one, an engine only when the node pins one. A take whose hash differs from
    the node's request now is stale."""
    record: dict[str, Any] = {"ability": body.get("ability"), "quality": body.get("quality"),
                              "words": body.get("words") or "",
                              "settings": dict(sorted((body.get("settings") or {}).items()))}
    if seed is not None:
        record["seed"] = int(seed)
    if body.get("engine"):
        record["engine"] = str(body["engine"])          # a Maker pinned to one engine (S3e)
    if body.get("camera"):
        record["camera"] = body["camera"]               # a node's camera (Film plan A2)
    raw = json.dumps(record, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


__all__ = ["COMBINE", "COMBINE_FILMS", "COMBINE_PORTS", "COMBINE_SOUNDS", "STUDIO_INPUTS",
           "studio_inputs", "combine_ability",
           "numbered", "reads_ports", "studio_abilities", "studio_palette",
           "MEDIA_WORD", "PICTURE_OUTPUTS", "PlanError", "feeds", "input_hash", "inputs_of",
           "js_trim", "typed_words",
           "order_edges", "output_of", "palette_of", "ports_of", "run_order", "submit_body",
           "upstream_modules", "NODE_RULES", "WIRE_RULES", "WORDS_VARIANT", "fits", "node_name",
           "node_problems", "words_maker",
           "wire_problems", "wire_rule", "wires"]
