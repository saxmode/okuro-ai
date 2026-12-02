# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: THE ONE REQUEST BUILDER of a Studio node (okuro Studio rebuild, slice
#          S1 §3) — what one node sends to Make, built in ONE place for the run
#          (jobs/studio_flow), the stale check, the estimate (media/studio_runs)
#          and the page's preview (GET /api/make/flows/{id}/nodes/{n}/request).
#          build(doc, node, *, results) -> Request:
#            1. the v2 doc is checked against the kinds table (media/studio_kinds):
#               every wire's input is one the target's MODEL takes (else it stays,
#               "Not used by <model>", owner Q6 A), its ``accepts`` holds what the
#               output carries, a required input is connected ("Needs <label>");
#            2. v2 wires are TRANSLATED into the engine's own doc, what the kept
#               compiler understands (studio_plan, studio_roles, use_as_compile —
#               never rewritten): a port wire; a role edge for an input that
#               enters as a role (a property -> its reader handle, read on demand
#               as before; the whole item -> the whole picture); a film's last
#               frame -> a start or end picture (the kept G7 role edge); a
#               property or his own word wired into a Text input -> ONE words
#               line "<label>: <his edit, or what okuro read>" (owner D1 A);
#            3. the kept path runs — the plain request (studio_runs.maker_body) or
#               the role request and its compiled plan (studio_runs.role_request
#               -> use_as_compile.compile_roles): the plain / role choice stays
#               INSIDE build — and ONE hash of what it sends (the take's
#               input_hash: studio_plan.input_hash or studio_roles.role_hash).
#          QUALITY (owner 2026-11-25): each maker runs at the flow's quality unless
#          it was set its own (studio_doc.quality_of) — the engine doc's node
#          carries it, so the run, the stale check, the estimate and the preview
#          send the same one; the model stays the node's (pinned), only its
#          effort follows (the Recipe's settings for that quality).
#          A v1 doc is refused in plain words ("Made with the old Studio"); a doc
#          with no ``v`` IS the engine's doc (film planner, engine tests) and goes
#          straight to step 3.
# index: words (OLD_STUDIO, NOT_USED, NEEDS …) · Contract / contract_of (step 1 + 2, once
#        per doc) · engine_doc · path_of · build (step 3) · public · refusals (the run
#        start check) · preview (the route) · plain_refusal
# AGENT_HEADER_END -->
"""The one request builder: a Studio node -> what it sends to Make."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from okuro.media import studio_doc as D
from okuro.media import studio_kinds as K

log = logging.getLogger("okuro.media.studio_request")

# --- the words a request says -------------------------------------------------------------

OLD_STUDIO = D.OLD_STUDIO
NOT_USED = "Not used by {model}"
NEEDS = "Needs {labels}"
NO_MODEL_CHOSEN = "{kind} has no model chosen — pick one"
MODEL_GONE = "{model} is not a model of {kind} here now — pick another"
GONE_FROM = "a connection into {name} comes from a node that is no longer in the flow"
SELF = "{name} is connected to itself"
NO_INPUTS = "{name} takes nothing — connect it into a node that makes something"
NO_OUTPUT = "{src} has no output '{out}'"
TAKES = "{label} takes {takes} — {what} is {brought}"
ONE_ONLY = "{label} takes one connection — the newer one is used"
NOT_A_FRAME_PORT = "a last frame goes into a start or end picture"
NOT_A_MAKER = "{name} makes nothing, so it sends nothing to Make"
GONE = "the node is no longer in the flow"
NOT_PLANNED = "okuro could not plan what this step uses"

#: A type in a sentence ("Start frame takes a picture — Text is words").
TYPE_WORDS = {"image": "a picture", "film": "a film", "sound": "a sound", "text": "words",
              "3d": "a 3D object", "mask": "a mask", "depth": "a depth map",
              "character": "a character", "clothing": "clothing", "lighting": "lighting",
              "scene": "a scene", "angle": "an angle", "motion": "motion",
              K.OWN: "a property you added"}

#: A source node's or a Text node's kind, which holds and never makes.
_HOLDS = ("source", "text")


def _words(types) -> str:
    said = [TYPE_WORDS.get(t, t) for t in dict.fromkeys(types)]
    return said[0] if len(said) == 1 else ", ".join(said[:-1]) + f" or {said[-1]}"


# --- steps 1 + 2: the doc against the kinds table, translated -----------------------------

@dataclass
class Contract:
    """One doc checked and translated once (every node of a run reads it)."""

    doc: dict
    v2: bool
    engine: dict                                     # the engine's own doc
    tbl: Optional[dict] = None
    models: dict = field(default_factory=dict)       # node -> its model entry (kinds table)
    refused: dict = field(default_factory=dict)      # node -> [why its request cannot be made]
    unused: dict = field(default_factory=dict)       # node -> [{wire, in, says}]
    needs: dict = field(default_factory=dict)        # node -> ["Needs <label>"]
    lines: dict = field(default_factory=dict)        # node -> [{wire, src, label, handle, said}]
    text_wired: dict = field(default_factory=dict)   # node -> an item is wired into its words

    def say(self, node: str, key: str, value) -> None:
        getattr(self, key).setdefault(node, []).append(value)


def _name(node: dict, tbl: Optional[dict]) -> str:
    """How a refusal names a node: its kind's word (a source: its item's name)."""
    if node.get("kind") == "source":
        return str((node.get("item") or {}).get("name") or "the item")
    return str((K.find_kind(tbl or {}, node.get("kind")) or {}).get("label") or node.get("kind"))


def _outputs(node: dict, tbl: dict) -> list[dict]:
    kind = K.find_kind(tbl, node.get("kind")) or {}
    if node.get("kind") == "source":
        media = (node.get("item") or {}).get("media")
        return list((kind.get("outputs_by") or {}).get(K.MEDIUM_TYPE.get(media, ""), []))
    return list(kind.get("outputs") or [])


def _out_type(node: dict, out: str, tbl: dict) -> Optional[tuple[str, str]]:
    """``(type, label)`` of output ``out`` of ``node``, or None: it has none."""
    if out.startswith(f"{K.OWN}:"):
        word = out[len(K.OWN) + 1:]
        mine = [w for w in node.get("own") or [] if isinstance(w, str)]
        return (K.OWN, word) if node.get("kind") == "source" and word in mine else None
    o = next((x for x in _outputs(node, tbl) if x["key"] == out), None)
    return (o["type"], o["label"]) if o else None


def _frame_role(module: Optional[str], port: str) -> Optional[str]:
    """The "use as" role of a picture port a film's last frame can go into: its
    own role (an end picture: end_frame), else the start picture's."""
    from okuro.ai_models import recipes as R
    from okuro.media import use_as as U

    spec = (((R.get_module(str(module)) if module else None) or {}).get("ports") or {}).get(port) or {}
    role = U.canonical(spec.get("role")) if spec.get("role") else None
    if role in ("start_frame", "end_frame"):
        return role
    from okuro.media.use_as_coverage import START_PORT

    return "start_frame" if port == START_PORT and not spec.get("role") else None


def contract_of(doc: dict, tbl: Optional[dict] = None) -> Contract:
    """Steps 1 + 2 for every node of ``doc``. A doc that is not v2 is the
    engine's doc already (a v1 doc is refused by :func:`build`)."""
    if not D.is_v2(doc):
        return Contract(doc=doc, v2=False, engine=doc)
    from okuro.media import studio_roles as RO
    from okuro.media.studio_plan import COMBINE

    tbl = tbl if tbl is not None else K.table()
    c = Contract(doc=doc, v2=True, engine={}, tbl=tbl)
    nodes = [n for n in doc.get("nodes") or [] if isinstance(n, dict)]
    by_id = {n["id"]: n for n in nodes}
    enodes: list[dict] = []
    for n in nodes:
        kind, place = n.get("kind"), {"x": n.get("x", 0), "y": n.get("y", 0)}
        if kind == "source":
            item = n.get("item") or {}
            said = {}
            for out, words in (n.get("said") or {}).items():
                handle = (K.HANDLE_OF.get(out) or
                          (f"{RO.LENS}{out[len(K.OWN) + 1:]}" if out.startswith(f"{K.OWN}:") else None))
                if handle and isinstance(words, str) and words.strip():
                    said[handle] = words
            enodes.append({"id": n["id"], "kind": "input", **place,
                           "asset": ({"id": item["asset"], "media": item.get("media"),
                                      "name": item.get("name") or ""} if item.get("asset") else None),
                           **({"said": said} if said else {}),
                           **({"cast": item["cast"]} if item.get("cast") else {})})
            continue
        if kind == "text":
            # his words — "Written by you" (studio_kinds.WRITTEN, the default; also no
            # model at all) never runs; a REWRITE model (the Write Module's) makes it a
            # maker that runs once something is wired into its Text input (OWNER FIX 3)
            model = K.find_model(tbl, kind, n.get("model") or K.WRITTEN["id"])
            if model is None:
                c.say(n["id"], "refused", MODEL_GONE.format(model=n["model"], kind="Text"))
            else:
                c.models[n["id"]] = model
            enodes.append({"id": n["id"], "kind": "prompt", **place, "text": n.get("text") or ""})
            continue
        entry = K.find_kind(tbl, kind) or {}
        label = entry.get("label") or str(kind)
        model = K.find_model(tbl, kind, n.get("model"))
        if not entry.get("models"):
            c.say(n["id"], "refused", f"{label}: {K.NO_MODEL}")
        elif not n.get("model"):
            c.say(n["id"], "refused", NO_MODEL_CHOSEN.format(kind=label))
        elif model is None:
            c.say(n["id"], "refused", MODEL_GONE.format(model=n["model"], kind=label))
        else:
            c.models[n["id"]] = model
        module = (model or {}).get("module")
        enode = {"id": n["id"], "kind": "module", "module": module, **place,
                 "quality": D.quality_of(doc, n)}     # its own, else the flow's
        if model and module != COMBINE:
            enode["engine"] = model["id"]          # the model is REQUIRED: always pinned
        for key in ("settings", "camera"):
            if isinstance(n.get(key), dict) and n[key]:
                enode[key] = n[key]
        enodes.append(enode)
    edges: list[dict] = []
    taken: dict = {}
    for w in doc.get("wires") or []:
        if not isinstance(w, dict):
            continue
        f, t = w.get("from") or {}, w.get("to") or {}
        src, dst = by_id.get(f.get("node")), by_id.get(t.get("node"))
        if dst is None:
            continue                                # into a node that is gone: nobody to tell
        name = _name(dst, tbl)
        if src is None:
            c.say(dst["id"], "refused", GONE_FROM.format(name=name))
            continue
        if src["id"] == dst["id"]:
            c.say(dst["id"], "refused", SELF.format(name=name))
            continue
        if dst.get("kind") == "source":
            # a source holds its item (a Text node written by him: its model takes no
            # input, so a wire into it stays, "Not used by Written by you")
            c.say(dst["id"], "refused", NO_INPUTS.format(name=name))
            continue
        model = c.models.get(dst["id"])
        if model is None:
            continue                                # the node's own refusal says why
        spec = K.input_of(model, t.get("in"))
        if spec is None:
            c.say(dst["id"], "unused", {"wire": w.get("id"), "in": t.get("in"),
                                        "says": NOT_USED.format(model=model["name"])})
            continue
        out = str(f.get("out") or "")
        got = _out_type(src, out, tbl)
        if got is None:
            c.say(dst["id"], "refused", NO_OUTPUT.format(src=_name(src, tbl), out=out))
            continue
        typ, olabel = got
        if typ not in spec["accepts"]:
            c.say(dst["id"], "refused", TAKES.format(label=spec["label"], takes=_words(spec["accepts"]),
                                                     what=olabel, brought=TYPE_WORDS.get(typ, typ)))
            continue
        line = "port" in spec["enters"] and (typ in K.PROPERTY_TYPES or typ == K.OWN)
        if src.get("kind") not in _HOLDS and out != K.LAST_FRAME and (line or "role" in spec["enters"]):
            # the kept compiler's own words (studio_roles.source_of): S3 reads a maker's result
            c.say(dst["id"], "refused", RO.MAKER_SOURCE)
            continue
        said = (src.get("said") or {}).get(out)
        said = said.strip() if isinstance(said, str) and said.strip() else None
        if line:
            word = out[len(K.OWN) + 1:] if typ == K.OWN else None
            c.say(dst["id"], "lines", {"wire": w.get("id"), "src": src["id"],
                                       "label": word or K.LABEL_OF.get(out, out),
                                       "handle": f"{RO.LENS}{word}" if word else K.HANDLE_OF[out],
                                       "said": said})
            continue
        key = (dst["id"], t.get("in"))
        if key in taken:
            c.say(dst["id"], "refused", ONE_ONLY.format(label=spec["label"]))
            continue
        taken[key] = w.get("id")
        enters = spec["enters"]
        if "port" in enters and out != K.LAST_FRAME:
            edges.append({"id": w.get("id"), "from": src["id"], "to": dst["id"],
                          "port": enters["port"]})
            if enters["port"] == "text":
                c.text_wired[dst["id"]] = True
            continue
        if "port" in enters:
            role = _frame_role(model.get("module"), enters["port"])
            if role is None:
                taken.pop(key)
                c.say(dst["id"], "refused", NOT_A_FRAME_PORT)
                continue
            handle = RO.LAST_FRAME
        else:
            role = enters["role"]
            handle = (None if out == K.ITEM else RO.LAST_FRAME if out == K.LAST_FRAME
                      else K.HANDLE_OF.get(out))
        edge = {"id": w.get("id"), "from": {"node": src["id"], "handle": handle},
                "to": {"node": dst["id"]}, "use_as": role}
        if said and handle and handle != RO.LAST_FRAME:
            edge["words"] = said                    # his edit of the property moves on (Q7 C)
        edges.append(edge)
    # a required input with nothing connected (a property line gives words too; a
    # Film the music is made for gives its words: studio_plan.inputs_of's own rule)
    for nid, model in c.models.items():
        have = {k for (n, k) in taken if n == nid}
        reads = any(i.get("reads") and i["key"] in have for i in model["inputs"])
        gap = [i["label"] for i in model["inputs"] if i["required"] and i["key"] not in have
               and not ("port" in i["enters"] and i["enters"]["port"] == "text"
                        and (c.lines.get(nid) or reads))]
        if gap:
            c.say(nid, "needs", NEEDS.format(labels=" and ".join(gap)))
    # a Text node with a rewrite model and something wired into its words RUNS: the
    # Write Module's maker, his words first (studio_plan.typed_words, OWNER FIX 3)
    for i, en in enumerate(enodes):
        src = by_id.get(en["id"]) or {}
        model = c.models.get(en["id"])
        if src.get("kind") == "text" and model and model.get("module") \
                and (c.text_wired.get(en["id"]) or c.lines.get(en["id"])):
            enodes[i] = {"id": en["id"], "kind": "module", "module": model["module"],
                         "engine": model["id"], "x": en["x"], "y": en["y"],
                         "quality": D.quality_of(doc, src), "text": src.get("text") or ""}
    c.engine = {"nodes": enodes, "edges": edges}
    return c


def engine_doc(doc: dict, tbl: Optional[dict] = None) -> dict:
    """The engine's own doc of ``doc`` (a v2 doc translated; any other as it is)."""
    return contract_of(doc, tbl).engine


def path_of(engine: dict, node_id: str) -> str:
    """``role`` when the node takes something through a role edge (its plan is
    compiled), else ``plain`` — THE choice build makes (studio_roles.has_roles)."""
    from okuro.media import studio_roles as RO

    return "role" if RO.has_roles(engine, node_id) else "plain"


# --- step 3: the kept path, one Request ---------------------------------------------------

def plain_refusal(exc: BaseException) -> str:
    """A compile refusal in plain words (its own messages are sentences)."""
    from okuro.media import make
    from okuro.media import use_as_compile as UC

    if isinstance(exc, make.NotReady):
        return "this step cannot run here now"
    if isinstance(exc, (UC.CompileError, UC.NotFound, ValueError)):
        return str(exc).rstrip(".") or NOT_PLANNED
    return NOT_PLANNED


def _stored(asset=None, text=None, lens=None):
    from okuro.media import studio_roles as RO

    return RO.stored_reading(asset, text, lens=lens)


def _empty(node_id: str) -> dict:
    return {"node": node_id, "path": None, "ability": None, "engine": None, "words": "",
            "files": {}, "roles": [], "lines": [], "settings": {}, "camera": None,
            "quality": None, "needs": [], "refused": [], "unused": [], "badges": {},
            "waiting": False, "after": [], "park": False, "hash": None, "body": None,
            "request": None, "plan": None}


def _lines(c: Contract, node_id: str, reading: Callable) -> tuple[list[str], bool, Optional[dict]]:
    """The words lines of the properties and his own words wired into the node's
    Text input (owner D1 A): ``(lines, waiting, refusal)`` — read on demand like
    any property (studio_roles.source_of), his edit first."""
    from okuro.media import studio_roles as RO

    out, waiting = [], False
    for ln in c.lines.get(node_id) or []:
        edge = {"id": ln["wire"], "from": {"node": ln["src"], "handle": ln["handle"]},
                "to": {"node": node_id}, "use_as": RO.OWN,
                **({"words": ln["said"]} if ln["said"] else {})}
        try:
            src = RO.source_of(c.engine, edge, reading)
        except RO.PropertyNotFound as exc:
            return out, waiting, {"says": str(exc), "park": False}
        except RO.RoleError as exc:
            return out, waiting, {"says": str(exc), "park": True}
        if src.get("waiting"):
            waiting = True
            continue
        ref = src.get("reading") or {}
        text = ref.get("words") or RO.reading_field({"id": ref.get("id")}, f"handle:{ref.get('handle')}")
        text = " ".join(str(text or "").split())
        if text:
            out.append(RO.OWN_LINE.format(word=" ".join(str(ln["label"]).split()), text=text))
    return out, waiting, None


def _role_error(req: dict, exc: Exception) -> dict:
    """A role the run cannot use (studio_roles.RoleError): refused, the person
    fixes it (the run parks) — unless what it uses is a maker that has made
    nothing YET (studio_roles.EMPTY_SOURCE): the run makes it first, so it is
    ``after``, never a refusal (a film's last frame before the film is made)."""
    from okuro.media import studio_roles as RO

    if str(exc) == RO.EMPTY_SOURCE:
        req["after"].append(str(exc))
        return req
    req.update(refused=[str(exc)], park=True)
    return req


def _file_ports(pal: list[dict], node: dict) -> set:
    from okuro.media import studio_plan as SP

    return {p["port"] for p in SP.ports_of(pal, node) if p.get("media") != "text"}


def build(doc: dict, node_id: str, *, results: Optional[dict] = None,
          pal: Optional[list] = None, tbl: Optional[dict] = None,
          reading: Optional[Callable[..., Optional[dict]]] = None,
          frame: Optional[Callable[[str], Optional[str]]] = None,
          read_text: Optional[Callable[[str], str]] = None,
          compile_fn: Optional[Callable[[dict], dict]] = None, plan: bool = True,
          contract: Optional[Contract] = None) -> dict:
    """THE request of one node of ``doc`` — ``results`` = each Maker's chosen
    result ``{node: {asset, media}}`` (studio_runs.results_of). ``reading(asset=,
    text=, lens=)`` answers a done reading or None (default: stored ones only —
    the run passes its own, which reads now); ``frame(clip)`` a film's last
    frame (default: one cut before); ``compile_fn(request)`` the role compiler
    (default: use_as_compile.compile_roles); ``plan=False``: no compile (the run
    start check). The Request (a dict): ``path`` (plain | role), ``ability``,
    ``engine``, ``words``, ``files {port: asset}``, ``roles``, ``lines``,
    ``settings`` (knobs), ``camera``, ``quality``, ``needs`` (a required input
    with nothing connected), ``refused`` (it cannot be made as drawn — ``park``:
    the person fixes it), ``unused`` (a connection its model does not take),
    ``badges``, ``waiting`` (a reading or frame is not there yet), ``after`` (a
    connected input holds nothing yet: the run makes it first), ``hash`` (THE
    input hash of what it sends), ``body`` (the plain Make body), ``request`` /
    ``plan`` (the role path's compile request and plan)."""
    from okuro.media import studio_plan as SP
    from okuro.media import studio_roles as RO
    from okuro.media import studio_runs as RUNS

    req = _empty(node_id)
    if D.is_old(doc):
        req["refused"] = [OLD_STUDIO]
        return req
    c = contract or contract_of(doc, tbl)
    edoc = c.engine
    node = RUNS._node(edoc, node_id)
    if node is None:
        req["refused"] = [GONE]
        return req
    if node.get("kind") != "module":
        if node_id in c.models or c.refused.get(node_id):
            # a Text node with a rewrite model and nothing wired into it: words only, what it needs
            req.update(needs=list(c.needs.get(node_id) or []), refused=list(c.refused.get(node_id) or []),
                       unused=list(c.unused.get(node_id) or []))
            return req
        req["refused"] = [NOT_A_MAKER.format(name=_name(
            next((n for n in doc.get("nodes") or [] if n.get("id") == node_id), node), c.tbl))]
        return req
    req.update(ability=node.get("module"), engine=node.get("engine"),
               quality=node.get("quality") or "quick", camera=node.get("camera"),
               needs=list(c.needs.get(node_id) or []), unused=list(c.unused.get(node_id) or []),
               refused=list(c.refused.get(node_id) or []))
    if req["refused"]:
        return req
    pal = RUNS.flow_palette() if pal is None else pal
    reading = reading or _stored
    read_text = read_text or RUNS.text_of
    lines, waiting, bad = _lines(c, node_id, reading)
    if bad is not None:
        req.update(refused=[bad["says"]], park=bad["park"])
        return req
    # a line is words: with nothing else in the Text input they ARE its words (typed
    # first, studio_plan.typed_words), else they follow what is wired there
    tail = lines
    if lines and not c.text_wired.get(node_id):
        node = {**node, "text": "\n".join(lines)}
        edoc = {**edoc, "nodes": [node if n.get("id") == node_id else n
                                  for n in edoc.get("nodes") or []]}
        tail = []
    req["lines"] = list(lines)
    req["waiting"] = waiting
    req["path"] = path_of(edoc, node_id)
    if req["path"] == "role":
        return _role(req, edoc, node, pal, results, reading, read_text, frame, compile_fn, plan,
                     tail)
    body = None
    try:
        body = RUNS.maker_body(edoc, pal, node_id, read_text, results or {}, reading=reading)
    except SP.PlanError as exc:
        # a connected input that holds nothing yet: the run makes it first (v2); the
        # engine's doc says it in its own words (needs words first)
        if not req["needs"]:
            req["after" if c.v2 else "needs"].append(str(exc))
    except RO.ReadingWait:
        req["waiting"] = True
    except RO.PropertyNotFound as exc:
        req["refused"] = [str(exc)]
        return req
    except RO.RoleError as exc:
        return _role_error(req, exc)
    if body is None:
        body = RUNS.with_node_parts(SP.submit_body(edoc, pal, node_id, read_text,
                                                   results=results or {}, strict=False), node)
    if tail and not req["waiting"]:
        body = {**body, "words": "\n".join(w for w in (body.get("words") or "", *tail) if w)}
    files = _file_ports(pal, node)
    settings = body.get("settings") or {}
    req.update(body=body, ability=body.get("ability"), engine=body.get("engine"),
               words=body.get("words") or "", quality=body.get("quality"),
               camera=body.get("camera"),
               files={p: v for p, v in settings.items() if p in files},
               settings={p: v for p, v in settings.items() if p not in files},
               hash=SP.input_hash(body, RUNS.pinned_seed(node)))
    return req


def _role(req: dict, edoc: dict, node: dict, pal: list, results: Optional[dict],
          reading: Callable, read_text: Callable, frame: Optional[Callable],
          compile_fn: Optional[Callable], plan: bool, tail: list[str]) -> dict:
    """The role path: the kept compile request (studio_runs.role_request) and,
    with ``plan``, its compiled plan (``ok: false`` is refused: the person
    fixes it, as the run parks on it)."""
    from okuro.media import studio_roles as RO
    from okuro.media import studio_runs as RUNS

    try:
        got = RUNS.role_request(edoc, node, pal, {}, reading=reading, read_text=read_text,
                                frame=frame, results=results or {})
    except RO.PropertyNotFound as exc:
        req["refused"] = [str(exc)]
        return req
    except RO.RoleError as exc:
        return _role_error(req, exc)
    if got is None or req["waiting"]:
        req["waiting"] = True
        return req
    request, files = got
    if tail:
        request = {**request, "lines": [*(request.get("lines") or []), *tail]}
    req.update(request=request, files=dict(files), roles=list(request.get("roles") or []),
               lines=list(request.get("lines") or []), words=request.get("words") or "",
               settings=RUNS.node_knobs(node))
    if not plan:
        return req
    if compile_fn is None:
        from okuro.media.use_as_compile import compile_roles

        compile_fn = lambda r: compile_roles(**r)  # noqa: E731
    try:
        compiled = compile_fn(request)
    except Exception as exc:  # noqa: BLE001 — the compile says why in plain words
        req.update(refused=[plain_refusal(exc)], park=True)
        return req
    if not compiled.get("ok"):
        req.update(refused=[compiled.get("notice") or NOT_PLANNED], park=True,
                   badges=compiled.get("badges") or {})
        return req
    steps = compiled.get("plan") or []
    final = steps[-1] if steps else {}
    req.update(plan=steps, badges=compiled.get("badges") or {},
               ability=final.get("module") or req["ability"],
               engine=final.get("engine") or req["engine"], words=final.get("words") or "",
               hash=RO.role_hash(request, steps, files, RUNS.node_parts(node)))
    return req


#: What the page is shown of a Request (``body`` / ``request`` / ``plan`` stay: they
#: are what is sent; nothing internal is left out because nothing internal is in it).
def public(req: dict) -> dict:
    return dict(req)


def _needs_of(c: Contract, nid: str) -> Optional[str]:
    """What a node lacks, as its labels ("Start frame"), or None."""
    words = (c.needs.get(nid) or [None])[0]
    return words[len("Needs "):] if words and words.startswith("Needs ") else words


def needs_says(c: Contract, nid: str, *, asked: bool = True) -> Optional[str]:
    """A node's Needs in words: its own ("Needs Start frame") when it is the
    node asked for, else named ("Film needs Start frame")."""
    lacks = _needs_of(c, nid)
    if lacks is None:
        return None
    if asked:
        return NEEDS.format(labels=lacks)
    node = next((n for n in c.doc.get("nodes") or [] if n.get("id") == nid), {})
    return f"{_name(node, c.tbl)} needs {lacks}"


def needs_skips(c: Contract, plan: list[str]) -> dict:
    """OWNER FIX 1 (S1 review, 2026-11-25): a node of ``plan`` with a required
    input nothing is connected to never starts — Run all SKIPS it and every
    node downstream of it in the plan (studio_plan.order_edges). ``{node:
    why}`` in plan order: "Skipped: Needs Start frame" for the node, "Skipped:
    Film needs Start frame" for what depends on it. {} for the engine's doc."""
    from okuro.media import studio_plan as SP

    if not c.v2:
        return {}
    want = set(plan)
    cause = {n: n for n in plan if _needs_of(c, n)}
    edges = SP.order_edges(c.engine)
    frontier = list(cause)
    while frontier:
        n = frontier.pop(0)
        for e in edges:
            to = e.get("to")
            if e.get("from") == n and to in want and to not in cause:
                cause[to] = cause[n]
                frontier.append(to)
    return {n: (f"Skipped: {needs_says(c, n)}" if cause[n] == n
                else f"Skipped: {needs_says(c, cause[n], asked=False)}")
            for n in plan if n in cause}


def refusals(doc: dict, nodes, *, pal: Optional[list] = None,
             contract: Optional[Contract] = None, asked=None) -> list[dict]:
    """THE RUN START CHECK (design §3: ``build().refused``): every node of
    ``nodes`` that cannot start as drawn, as studio_runs.BadFlow problems
    ``{edge, node, port, ports, rule, says}`` — ``needs`` (a required input
    nothing is connected to, OWNER FIX 1: it never starts; ``says`` is its
    Needs words for a node in ``asked``, else it is named) or ``refused`` (its
    request is refused as drawn). Nothing is read, cut or compiled for it: a
    property not read yet is a wait, never a refusal here."""
    if D.is_old(doc):
        return [{"edge": None, "node": None, "port": None, "ports": [], "rule": "old_studio",
                 "says": OLD_STUDIO}]
    c = contract or contract_of(doc)
    if not c.v2:
        return []                                  # the engine's doc: checked as before
    out = []
    mine = set(asked) if asked is not None else set(nodes)
    for nid in [n.get("id") for n in c.engine.get("nodes") or [] if n.get("id") in set(nodes)]:
        lacks = needs_says(c, nid, asked=nid in mine)
        if lacks:
            out.append({"edge": None, "node": nid, "port": None, "ports": [], "rule": "needs",
                        "says": lacks})
        req = build(doc, nid, results={}, pal=pal, contract=c, plan=False,
                    reading=lambda **_kw: None, frame=lambda _clip: None)
        for says in req["refused"]:
            out.append({"edge": None, "node": nid, "port": None, "ports": [], "rule": "refused",
                        "says": says})
    return out


def preview(flow_id: str, node_id: str, *, db: Any = None, pal: Optional[list] = None) -> dict:
    """GET /api/make/flows/{id}/nodes/{n}/request — the node's request now,
    from the chosen takes upstream and the stored readings (nothing is read,
    cut or made for it). KeyError: no such flow here."""
    from okuro.media import studio_flows
    from okuro.media import studio_runs as RUNS

    flow = studio_flows.get(flow_id, db=db)
    if flow is None:
        raise KeyError(flow_id)
    pal = RUNS.flow_palette() if pal is None else pal
    doc = flow["doc"]
    if D.is_old(doc):
        return public(build(doc, node_id))
    c = contract_of(doc)
    chosen = RUNS.chosen_takes(flow_id, db=db)
    results = RUNS.results_of(chosen, c.engine, pal)

    def compile_cached(request: dict) -> dict:
        from okuro.media.use_as_compile import compile_roles

        return RUNS._compile_cached(f"preview:{flow_id}:{node_id}", request, compile_roles)

    return public(build(doc, node_id, results=results, pal=pal, contract=c,
                        compile_fn=compile_cached))


__all__ = ["Contract", "GONE", "MODEL_GONE", "NEEDS", "NOT_USED", "NO_MODEL_CHOSEN", "OLD_STUDIO",
           "TYPE_WORDS", "build", "contract_of", "engine_doc", "needs_says", "needs_skips",
           "path_of", "plain_refusal", "preview", "public", "refusals"]
