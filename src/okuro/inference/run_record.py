# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Run record TRUTH (okuro-produce R3, design c6fada24 §4). What a run
#          executed is read from the graph ComfyUI was actually given — not
#          from the request — and what it produced is read from the output
#          file itself (PIL / ffprobe). Both go into an asset's ``meta.run``
#          next to Make's request record ``meta.recipe`` (kept exactly as is:
#          16 SQL readers incl. usage last-used, critique L5).
# index:
#   def graph_sha256
#   def walk_executed     (submitted graph + the Recipe's input map -> EVERY declared
#                          slot's value + the facts named by FACT_SLOTS, read by
#                          slot name, never by node class (Onboarding v2 P1, W5);
#                          no input map = the sampler walk, read by input NAME —
#                          what the execution budget estimates work from)
#   def slot_values       (submitted graph + input map -> {slot: value})
#   def probe_output      (file -> width/height/frames/fps/codec/duration)
#   def mismatches        (executed vs probe -> the facts that disagree)
#   def build_run         (one meta.run dict; model shelf M1: + pick {model, kind,
#                          kind_by, rule} — which model ran and why; model chips:
#                          + compare {group, index, total} — one make of several;
#                          model shelf M5: + changes {way, format …} — a re-make in
#                          another format / an extend; acceptance P3a: + image_digest,
#                          lease, accepted — each only when known)
# AGENT_HEADER_END -->
"""meta.run — what ran and what came out.

Class this fixes: "records state what was requested, not what ran"
(design §4b). One seam for every Comfy run: :meth:`ComfyAdapter.generate`
and :meth:`ComfyAdapter.run_graph` (the generic runner's path) both put
``executed`` + ``graph_sha256`` into their result meta; Make adds the probe
of the saved file and writes ``meta.run``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import subprocess
from fractions import Fraction
from pathlib import Path
from typing import Any, Optional

from okuro.inference.comfy_registry import BYPASS, DROP, is_switch
from okuro.inference.recipe_graph import negative_effective

log = logging.getLogger("okuro.inference.run_record")

#: The input-map slot names a record lifts to the top of ``executed`` — the
#: shared slot vocabulary of every Recipe's input map (what Made shows, what
#: :func:`mismatches` compares with the saved file). Read by SLOT NAME: a
#: graph of node classes okuro has never seen records them all the same.
FACT_SLOTS = ("width", "height", "frames", "fps", "seconds", "batch_size", "steps", "cfg",
              "sampler", "scheduler", "shift", "seed", "guidance")
#: Slots whose CFG decides whether the negative prompt acts.
_CFG_SLOTS = ("cfg", "cfg_high", "cfg_low")

# --- the sampler walk: a graph with NO input map ------------------------------
# Read by ComfyUI's core sampler classes and by input NAME (width, length,
# fps …), never by a model's own node class: what the execution budget
# (comfy.work_units) estimates a graph's work from. okuro ships no family
# graph (Onboarding v2 P5), so a run record always has its input map.

_SAMPLERS = ("KSampler", "KSamplerAdvanced")
_LORAS = ("LoraLoaderModelOnly", "LoraLoader")


def graph_sha256(graph: dict) -> str:
    return hashlib.sha256(json.dumps(graph, sort_keys=True, default=str)
                          .encode("utf-8")).hexdigest()


def _val(v):
    """A literal input value (a link is not a value)."""
    return None if (isinstance(v, list) and len(v) == 2 and isinstance(v[0], str)) else v


#: Slots whose value is already recorded under its own key (the words).
_TEXT_SLOTS = ("positive", "negative")


def slot_values(graph: dict, input_map: Optional[dict]) -> dict:
    """``{slot: value}`` for every input-map slot, read from the SUBMITTED graph
    — what was actually written, not what was asked. One target -> its value;
    several targets -> the value when they agree, else the list. Links (an
    input wired to another node) are not values; a slot mapped only to
    ``@bypass`` records whether its nodes are still in the graph (``lora:
    false`` = bypassed)."""
    g = graph or {}
    out: dict[str, Any] = {}
    for slot, target in (input_map or {}).items():
        if slot in _TEXT_SLOTS:
            continue
        vals, seen, gone = [], False, False
        for t in _targets(target):
            if not (isinstance(t, (list, tuple)) and len(t) == 2):
                continue
            node_id, field = t
            if field == BYPASS:
                seen, gone = True, gone or node_id not in g
                continue
            if is_switch(field):
                # an empty optional port's switch (CHAR-R): its input is gone
                seen = True
                gone = gone or node_id not in g or field[len(DROP):] not in (
                    (g[node_id].get("inputs") or {}))
                continue
            if node_id not in g:
                continue
            v = _val((g[node_id].get("inputs") or {}).get(field))
            if v is not None:
                vals.append(v)
        if vals:
            uniq = []
            for v in vals:
                if v not in uniq:
                    uniq.append(v)
            out[slot] = uniq[0] if len(uniq) == 1 else vals
        elif seen:
            out[slot] = not gone          # a LoRA slot: on, or bypassed (removed)
    return out


def _targets(target) -> list:
    """``[node, field]`` or ``[[node, field], …]`` -> a list of pairs."""
    if (isinstance(target, (list, tuple)) and target
            and isinstance(target[0], (list, tuple))):
        return list(target)
    return [target]


def _is_link(v) -> bool:
    return isinstance(v, list) and len(v) == 2 and isinstance(v[0], str)


def _stages(graph: dict) -> list[str]:
    """Sampler node ids of a graph in execution order (a sampler fed
    by another's latent runs after it)."""
    ids = [nid for nid, n in graph.items() if n.get("class_type") in _SAMPLERS]

    def depth(nid, d=0):
        lat = (graph[nid].get("inputs") or {}).get("latent_image")
        if _is_link(lat) and lat[0] in ids and d < 10:
            return depth(lat[0], d + 1) + 1
        return 0
    return sorted(ids, key=lambda i: (depth(i), i))


def _trace_text(graph: dict, ref) -> Optional[str]:
    """The text a conditioning input was encoded from, followed upstream with
    no node table: a node holding a literal ``text`` is the encoder; any
    other node passes on its input named for the output slot (``positive`` /
    ``negative``) or its ``conditioning``. ``""`` when the conditioning was
    zeroed on the way, None when no encoder is found."""
    zeroed, seen = False, 0
    while _is_link(ref) and seen < 20:
        seen += 1
        node = graph.get(ref[0])
        if node is None:
            return None
        inp = node.get("inputs") or {}
        if node.get("class_type") == "ConditioningZeroOut":
            zeroed = True
        text = inp.get("text", inp.get("tags"))
        if isinstance(text, str):
            return "" if zeroed else text
        slot = int(ref[1])
        nxt = ("positive", "negative")[slot] if slot < 2 and (
            ("positive", "negative")[slot] in inp) else "conditioning"
        ref = inp.get(nxt)
    return None


def _sampler_walk(g: dict) -> dict:
    """What a graph with no input map executes: its samplers, and the size /
    frame / fps / guidance values its nodes hold, read by input name."""
    stages = _stages(g)
    samplers = []
    for nid in stages:
        inp = g[nid]["inputs"]
        samplers.append({k: v for k, v in {
            "node": nid, "class": g[nid]["class_type"],
            "steps": _val(inp.get("steps")), "cfg": _val(inp.get("cfg")),
            "sampler": _val(inp.get("sampler_name")), "scheduler": _val(inp.get("scheduler")),
            "start_at_step": _val(inp.get("start_at_step")),
            "end_at_step": _val(inp.get("end_at_step")),
            "seed": _val(inp.get("noise_seed", inp.get("seed"))),
            "denoise": _val(inp.get("denoise")),
        }.items() if v is not None})
    out: dict[str, Any] = {"samplers": samplers}
    if samplers:
        out["steps"] = max((s.get("steps") or 0) for s in samplers)
        cfgs = [s.get("cfg") for s in samplers if s.get("cfg") is not None]
        out["cfg"] = cfgs[0] if len(set(cfgs)) == 1 else cfgs
        out["sampler"] = samplers[0].get("sampler")
        out["scheduler"] = samplers[0].get("scheduler")
        out["negative_effective"] = negative_effective(cfgs) if cfgs else None
        out["negative_sent"] = _trace_text(g, g[stages[0]]["inputs"].get("negative"))
        out["prompt_sent"] = _trace_text(g, g[stages[0]]["inputs"].get("positive"))
    # the latent's size / frames / seconds: first the nodes a sampler takes
    # its latent from, then any latent node — by wiring and input name only
    feeds = [ref[0] for nid in stages
             for ref in [(g[nid].get("inputs") or {}).get("latent_image")]
             if _is_link(ref) and ref[0] in g and ref[0] not in stages]
    for nid in feeds + [nid for nid, n in sorted(g.items())
                        if "Latent" in str(n.get("class_type"))]:
        inp = g[nid].get("inputs") or {}
        for k in ("width", "height", "batch_size"):
            if _val(inp.get(k)) is not None:
                out.setdefault(k, _val(inp[k]))
        if _val(inp.get("length")) is not None:
            out.setdefault("frames", _val(inp["length"]))
        if _val(inp.get("seconds")) is not None:
            out.setdefault("seconds", _val(inp["seconds"]))
    shifts, loras = [], []
    for nid, n in sorted(g.items()):
        ct, inp = n.get("class_type"), n.get("inputs") or {}
        if str(ct).startswith("ModelSampling") and _val(inp.get("shift")) is not None:
            shifts.append(_val(inp["shift"]))
        if _val(inp.get("fps")) is not None:
            out.setdefault("fps", _val(inp["fps"]))
        if ct in _LORAS:
            loras.append({"name": inp.get("lora_name"), "strength": inp.get("strength_model")})
        if ct not in _SAMPLERS and _val(inp.get("guidance")) is not None:
            out.setdefault("guidance", _val(inp["guidance"]))
    if shifts:
        out["shift"] = shifts[0] if len(set(shifts)) == 1 else shifts
    out["loras"] = loras
    return out


def _text_at(graph: dict, target) -> Optional[str]:
    """The literal text at a slot's first target that holds one."""
    for t in _targets(target):
        if isinstance(t, (list, tuple)) and len(t) == 2 and t[0] in graph:
            v = (graph[t[0]].get("inputs") or {}).get(t[1])
            if isinstance(v, str):
                return v
    return None


def walk_executed(graph: dict, input_map: Optional[dict] = None) -> dict:
    """Every value that decides the result, read from the SUBMITTED graph.

    With the Recipe's ``input_map`` (every Recipe run): ``slots`` holds EVERY
    declared slot's value, the :data:`FACT_SLOTS` among them are lifted to the
    top, and ``prompt_sent`` / ``negative_sent`` are the texts at the
    ``positive`` / ``negative`` slots — all read by slot name, so a graph of
    node classes okuro has never seen is recorded in full. Without one the
    sampler walk runs (what :func:`okuro.inference.comfy.work_units` reads)."""
    g = graph or {}
    if not input_map:
        return _sampler_walk(g)
    slots = slot_values(g, input_map)
    out: dict[str, Any] = {k: slots[k] for k in FACT_SLOTS if k in slots}
    cfgs: list = []
    for k in _CFG_SLOTS:
        v = slots.get(k)
        cfgs += [c for c in (v if isinstance(v, list) else [v])
                 if isinstance(c, (int, float)) and not isinstance(c, bool)]
    if cfgs:
        out["negative_effective"] = negative_effective(cfgs)
    for slot, key in (("positive", "prompt_sent"), ("negative", "negative_sent")):
        if slot in input_map:
            out[key] = _text_at(g, input_map[slot])
    out["slots"] = slots
    return out


def probe_output(path, kind: Optional[str] = None) -> dict:
    """Facts of the saved file itself. Pictures through PIL; clips and sound
    through ffprobe. Never raises: ``{"error": …}`` when it cannot tell."""
    p = Path(path)
    if not p.exists():
        return {"error": "file missing"}
    kind = kind or _kind_of(p)
    try:
        if kind == "image":
            from PIL import Image

            with Image.open(p) as im:
                return {"kind": "image", "width": im.width, "height": im.height,
                        "format": im.format}
        if kind in ("video", "audio"):
            return _ffprobe(p, kind)
        if kind == "3d":
            return {"kind": "3d", "bytes": p.stat().st_size}
    except Exception as exc:  # noqa: BLE001 — a probe never fails the run
        return {"kind": kind, "error": str(exc)[:200]}
    return {"kind": kind, "bytes": p.stat().st_size}


def _kind_of(p: Path) -> str:
    ext = p.suffix.lower()
    if ext in (".png", ".jpg", ".jpeg", ".webp"):
        return "image"
    if ext in (".webm", ".mp4", ".mkv", ".mov", ".gif"):
        return "video"
    if ext in (".mp3", ".wav", ".flac", ".ogg", ".opus"):
        return "audio"
    if ext in (".glb", ".gltf", ".obj"):
        return "3d"
    return "other"


def _ffprobe(p: Path, kind: str) -> dict:
    sel = "v:0" if kind == "video" else "a:0"
    cmd = ["ffprobe", "-v", "error", "-select_streams", sel, "-count_frames",
           "-show_entries", "stream=codec_name,width,height,r_frame_rate,nb_frames,"
           "nb_read_frames,duration:format=duration", "-of", "json", str(p)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        return {"kind": kind, "error": (r.stderr or "ffprobe failed").strip()[:200]}
    data = json.loads(r.stdout or "{}")
    st = (data.get("streams") or [{}])[0]
    dur = st.get("duration") or (data.get("format") or {}).get("duration")
    out: dict[str, Any] = {"kind": kind, "codec": st.get("codec_name")}
    if dur not in (None, "N/A"):
        out["duration_s"] = round(float(dur), 3)
    if kind == "video":
        out["width"], out["height"] = st.get("width"), st.get("height")
        frames = st.get("nb_read_frames") or st.get("nb_frames")
        if frames not in (None, "N/A"):
            out["frames"] = int(frames)
        if st.get("r_frame_rate") and st["r_frame_rate"] != "0/0":
            out["fps"] = float(Fraction(st["r_frame_rate"]))
    return out


def _declared(executed: dict, key: str):
    """A fact as the run DECLARED it: the Recipe's slot of that name when the
    run had an input map, else the sampler walk's fact."""
    slots = executed.get("slots")
    if isinstance(slots, dict):
        return slots.get(key)
    return executed.get(key)


def _num_values(v) -> list[float]:
    vals = v if isinstance(v, list) else [v]
    return [float(x) for x in vals
            if isinstance(x, (int, float)) and not isinstance(x, bool)]


def mismatches(executed: dict, output: dict) -> list[str]:
    """The facts where the file disagrees with the graph (a defect flag):
    the Recipe's declared ``width`` / ``height`` / ``frames`` / ``fps`` /
    ``seconds`` slots against the probe of the saved file. A slot mapped to
    several fields that hold different values disagrees unless the file
    matches one of them."""
    bad = []
    if not executed or not output or output.get("error"):
        return bad
    for k in ("width", "height", "frames"):
        e, o = _num_values(_declared(executed, k)), output.get(k)
        if e and o is not None and all(int(x) != int(o) for x in e):
            bad.append(f"{k}: graph {_declared(executed, k)}, file {o}")
    e, o = _num_values(_declared(executed, "fps")), output.get("fps")
    if e and o is not None and all(abs(x - float(o)) > 0.01 for x in e):
        bad.append(f"fps: graph {_declared(executed, 'fps')}, file {o}")
    e, o = _num_values(_declared(executed, "seconds")), output.get("duration_s")
    if e and o is not None and all(abs(x - float(o)) > max(1.0, 0.1 * x) for x in e):
        bad.append(f"seconds: graph {_declared(executed, 'seconds')}, file {o}")
    return bad


def build_run(*, run_meta: Optional[dict], module: str, quality: str, model_ref: Optional[str],
              user_params: Optional[dict] = None, output: Optional[dict] = None,
              timings: Optional[dict] = None, tweak: Optional[dict] = None,
              set_row: Optional[dict] = None, pick: Optional[dict] = None,
              compare: Optional[dict] = None, changes: Optional[dict] = None,
              accepted: Optional[bool] = None, image_digest: Optional[str] = None,
              lease: Optional[dict] = None, views: Optional[dict] = None) -> dict:
    """One ``meta.run`` (design §4b record shape).

    Model shelf M1 adds ``pick`` ({model, kind, kind_by, rule}): the model
    that ran (its engine id), the kind of the make, how the kind was known
    (user | guess | unsure) and the rule that chose the model (pin |
    favourite | suggestion | module) — only when the make has one (a test
    batch's run has none).

    Levers W1-runs adds: ``levers`` ({id: {value, default, changed}} for every
    lever the version declares), ``unapplied`` (Recipe settings the runner had
    no place for — never silently dropped), and the tweak links ``tweak_of`` /
    ``tweak_words`` / ``tweak_group`` (a same-seed re-run of a Made result).
    okuro-produce P2 adds ``prompt``: the user's words, the words the model
    got and whether the Recipe's translator made them. Prompt Sets P3 adds
    ``set`` ({run, row, values}): the Prompt Set run row this result was made
    for — only when there is one. Model chips add ``compare`` ({group, index,
    total}): this result's place in one make of several models — only then.
    Model shelf M5 adds ``changes`` ({way, format[, size, module]}): what a
    re-make in another format or an extend changed — only then. Make views
    adds ``views`` ({set, index, total, side, height, mechanism}): this
    result's view of a set of views of one picture — only then.

    Acceptance (okuro-produce P3a) adds, each only when known (the argument,
    else the runner's ``run_meta``): ``image_digest`` — the container image
    the run ran in; ``lease`` ({id, gpu, ...}) — the GPU lease it held; and
    ``accepted`` — whether the acceptance job's checks passed on this
    result (only the acceptance job knows; a Make run records none)."""
    rm = dict(run_meta or {})
    executed = rm.get("executed") or {}
    out = output or {}
    neg = rm.get("negative_effective")
    if neg is None:
        neg = executed.get("negative_effective")
    # the artefact the run proves (its registered graph / request) — a test
    # run reads it from THIS stored record (recipes._evidence); never dropped
    from okuro.ai_models.recipes import PROOF_KEYS

    proof = {k: rm[k] for k in PROOF_KEYS if rm.get(k)}
    digest = image_digest or rm.get("image_digest")
    held = lease if lease is not None else rm.get("lease")
    ok = accepted if accepted is not None else rm.get("accepted")
    return {
        **proof,
        "recipe_id": rm.get("recipe_id"), "recipe_version": rm.get("recipe_version"),
        # True = a test run of a pinned (draft/tested) version, not the live one
        "pinned": bool(rm.get("pinned")),
        "module": module, "mode": rm.get("mode"), "model_ref": model_ref,
        "quality": quality, "user_params": user_params or {},
        "executed": executed, "graph_sha256": rm.get("graph_sha256"),
        "output": out, "mismatch": mismatches(executed, out),
        "negative_effective": neg, "runtime_pin": rm.get("runtime_pin") or {},
        "timings": timings or {},
        "levers": rm.get("levers") or {},
        "unapplied": list(rm.get("unapplied") or []),
        "tweak_of": (tweak or {}).get("tweak_of"),
        "tweak_words": (tweak or {}).get("tweak_words"),
        "tweak_group": (tweak or {}).get("tweak_group"),
        # okuro-produce P2: the user's words and what the model got — the
        # Recipe's prompt step ({words, sent, translated[, translator]})
        **({"prompt": rm["prompt"]} if isinstance(rm.get("prompt"), dict) else {}),
        # okuro-produce P2 (driver): the driver that ran — its sha256, what
        # its pre changed and noted, what its post kept — only when there is one
        **({"driver": rm["driver"]} if isinstance(rm.get("driver"), dict) else {}),
        **({"set": dict(set_row)} if set_row else {}),
        **({"pick": {k: pick.get(k) for k in ("model", "kind", "kind_by", "rule")}}
           if pick else {}),
        **({"compare": {k: compare.get(k) for k in ("group", "index", "total")}}
           if compare else {}),
        **({"changes": dict(changes)} if changes else {}),
        **({"views": dict(views)} if views else {}),
        # okuro-produce P3a: the image, the lease and the acceptance verdict
        **({"image_digest": str(digest)} if digest else {}),
        **({"lease": dict(held)} if isinstance(held, dict) and held else {}),
        **({"accepted": bool(ok)} if isinstance(ok, bool) else {}),
    }


__all__ = ["FACT_SLOTS", "graph_sha256", "slot_values", "walk_executed", "probe_output",
           "mismatches", "build_run"]
