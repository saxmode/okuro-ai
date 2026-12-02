# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: ADVICE, never a gate (WP A6a, gap a6): a comfy-graph Recipe's graph
#          per declared mode — with each quality's settings filled the way a
#          run fills them — checked against a ComfyUI revision's STORED
#          capability snapshot (inference/comfy_snapshot: the runtime's own
#          /object_info). No lease, no GPU, no runtime start, nothing written.
#          The result says what an author may record as
#          measured.dry_validation with recipes_write; recipes_write and a
#          test run never read it.
# index:
#   def check_graph   (graph + object_info -> problems + notes; pure)
#   def revision_for  (the revision a Recipe's runs use: its pin, else the
#                      install unpinned runs use)
#   def dry_check     (a Recipe / draft -> per-mode advice + record_as)
# AGENT_HEADER_END -->
"""A Recipe's graph against what its ComfyUI revision said it can run.

**Why.** Every onboarding run wrote its own validator (gap a6, register:
3 runs) because nothing in okuro could say, before a GPU lease, whether a
graph's node classes, inputs, option values and ranges exist on the
revision that would run it. The revision's runtime already answered that in
its ``/object_info``; okuro keeps the last answer per revision
(:mod:`okuro.inference.comfy_snapshot`). This module reads it.

**Advice only.** Nothing here can refuse anything: no write, no test, no
run consults it (plan v2 §2 check 7 — no new gate). An author reads it and
may record it on a draft as ``measured.dry_validation`` (evidence, never
proof: :func:`okuro.ai_models.recipes.coverage` ignores it).

**What it does not judge.** A file okuro supplies at the run — a component
it links (its name is listed only after the link) or a person's file
(uploaded at the run) — is noted, not checked against the snapshot's lists.
An input the snapshot does not declare is a note (a dynamic input, or a
typo). No node class, model or mode is named here.
"""

from __future__ import annotations

import difflib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

#: The words every result carries: what this is and what it is not.
ADVICE = ("advice only — a check of the graph against the revision's stored capability "
          "snapshot (no runtime ran); it never blocks a write or a test run. To keep it on "
          "a draft, write record_as[mode] as measured.dry_validation.<mode> with "
          "recipes_write. A mode is proven only by its test run.")
_GROUPS = ("required", "optional")


def _is_link(v: Any) -> bool:
    return isinstance(v, list) and len(v) == 2 and isinstance(v[0], str)


def _options(spec) -> Optional[list]:
    from okuro.inference.comfy_snapshot import _options as options

    return options(spec)


#: ComfyUI's V3 schema type of a GROWING input group (``io.Autogrow``): the
#: API graph names each member ``<group>.<prefix><i>`` (or ``<group>.<name>``
#: of a fixed name list), between the template's ``min`` and ``max``.
AUTOGROW = "COMFY_AUTOGROW_V3"


def _grown(declared: dict, optional: set, name: str) -> Optional[tuple]:
    """``(member spec, optional?)`` when ``name`` is a member of a declared
    Autogrow group (:data:`AUTOGROW`) — the snapshot declares the GROUP, the
    graph names the member — else None. A member is optional when its group
    is, or when it lies past the group's ``min``."""
    group, dot, member = name.partition(".")
    spec = declared.get(group) if dot else None
    if not (isinstance(spec, (list, tuple)) and spec and spec[0] == AUTOGROW):
        return None
    tmpl = (spec[1] if len(spec) > 1 and isinstance(spec[1], dict) else {}).get("template") or {}
    names, prefix = tmpl.get("names"), str(tmpl.get("prefix") or "")
    if isinstance(names, list) and member in names:
        i = names.index(member)
    elif prefix and member.startswith(prefix) and member[len(prefix):].isdigit():
        i = int(member[len(prefix):])
    else:
        return None
    hi, lo = tmpl.get("max"), tmpl.get("min") or 0
    if isinstance(hi, int) and i >= hi:
        return None
    inner = tmpl.get("input") or {}
    member_spec = next(iter({**(inner.get("optional") or {}),
                             **(inner.get("required") or {})}.values()), None)
    return member_spec, (group in optional or not isinstance(lo, int) or i >= lo)


def check_graph(graph: dict, object_info: dict, *, input_map: Optional[dict] = None,
                supplied: Iterable[tuple] = (),
                registered: Optional[dict] = None) -> tuple[list[str], list[str]]:
    """``(problems, notes)`` of one API graph against ``object_info``.

    A problem: a node class the snapshot lacks; a required input missing; a
    link to a node not in the graph; a literal that is not one of its
    input's options, or outside its min / max; an input-map slot whose node
    is not in the ``registered`` graph (default ``graph``; a run may bypass
    a mapped node — then it is gone from the filled graph, rightly) or
    whose class has no such input. A note: an input the class does not
    declare; a value okuro ``supplied`` at the run (``(node, input)``
    pairs: linked components, a person's files). A slot's ``@drop:<input>``
    target (CHAR-R) must name an OPTIONAL input of its node's class. A member
    of a growing input group (``<group>.<member>``, :data:`AUTOGROW`) is read
    as declared by its group (CHAR-VID)."""
    from okuro.inference.comfy_registry import DROP, is_switch

    problems: list[str] = []
    notes: list[str] = []
    nodes = object_info if isinstance(object_info, dict) else {}
    given = {(str(n), str(f)) for n, f in supplied}
    declared_of: dict[str, dict] = {}
    optional_of: dict[str, set] = {}
    for nid in sorted(graph or {}, key=str):
        node = (graph or {}).get(nid) or {}
        cls = str(node.get("class_type") or "")
        entry = nodes.get(cls)
        if not isinstance(entry, dict):
            close = difflib.get_close_matches(cls, list(nodes), n=3, cutoff=0.6)
            problems.append(f"node {nid}: class {cls!r} is not in the snapshot"
                            + (f" (close: {', '.join(close)})" if close else ""))
            continue
        groups = entry.get("input") or {}
        required = groups.get("required") or {}
        declared = {**(groups.get("optional") or {}), **required}
        declared_of[str(nid)] = declared
        optional_of[str(nid)] = set(groups.get("optional") or {})
        inputs = node.get("inputs") or {}
        for name in required:
            # a growing group is there when one of its members is (``<group>.<member>``)
            if name not in inputs and not any(str(k).startswith(name + ".") for k in inputs):
                problems.append(f"node {nid} ({cls}): required input {name!r} is missing")
        for name, val in inputs.items():
            spec = declared.get(name)
            if spec is None and _grown(declared, optional_of[str(nid)], name):
                spec = _grown(declared, optional_of[str(nid)], name)[0] or ["*", {}]
            if spec is None:
                notes.append(f"node {nid} ({cls}): input {name!r} is none the snapshot "
                             f"declares (a dynamic input, or a typo)")
                continue
            if _is_link(val):
                if str(val[0]) not in graph:
                    problems.append(f"node {nid} ({cls}): input {name!r} is wired to node "
                                    f"{val[0]!r}, which is not in the graph")
                continue
            if (str(nid), name) in given:
                notes.append(f"node {nid} ({cls}): {name!r} is supplied at the run "
                             f"(not checked against the snapshot)")
                continue
            options = _options(spec)
            if options is not None:
                if val not in options:
                    shown = ", ".join(repr(o) for o in options[:5])
                    problems.append(f"node {nid} ({cls}): {name} = {val!r} is not one of its "
                                    f"{len(options)} options ({shown}"
                                    f"{', …' if len(options) > 5 else ''})")
                continue
            meta = spec[1] if isinstance(spec, (list, tuple)) and len(spec) > 1 \
                and isinstance(spec[1], dict) else {}
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                lo, hi = meta.get("min"), meta.get("max")
                if isinstance(lo, (int, float)) and val < lo:
                    problems.append(f"node {nid} ({cls}): {name} = {val} is below its min {lo}")
                if isinstance(hi, (int, float)) and val > hi:
                    problems.append(f"node {nid} ({cls}): {name} = {val} is above its max {hi}")
    for slot, target in (input_map or {}).items():
        pairs = target if (isinstance(target, list) and target
                           and isinstance(target[0], (list, tuple))) else [target]
        for t in pairs:
            if not (isinstance(t, (list, tuple)) and len(t) == 2):
                continue
            if isinstance(t[1], str) and t[1].startswith(DROP):
                # an empty optional port drops this input: it must be optional
                nid, inp = str(t[0]), t[1][len(DROP):]
                grown = _grown(declared_of.get(nid) or {}, optional_of.get(nid, set()), inp)
                if (nid in declared_of and inp not in optional_of.get(nid, set())
                        and not (grown and grown[1])):
                    problems.append(f"slot {slot!r} drops {inp!r} of node {nid} when its port "
                                    f"is empty, but {inp!r} is not an optional input of its "
                                    f"class — the run would miss a required input")
                continue
            if is_switch(t[1]):
                continue
            nid, field = str(t[0]), str(t[1])
            if nid not in (registered if registered is not None else graph or {}):
                problems.append(f"slot {slot!r} fills node {nid!r}, which is not in the graph")
            elif nid in declared_of and field not in declared_of[nid]:
                problems.append(f"slot {slot!r} fills {field!r} of node {nid}, an input its "
                                f"class does not declare")
    return problems, notes


def revision_for(rec: dict, *, db=None) -> Optional[str]:
    """The ComfyUI revision a Recipe's runs use: the one its pin names, else
    the revision whose home is the install unpinned runs use (None: no
    revision is known here)."""
    from okuro.inference import comfy_install, comfy_revisions

    named = comfy_revisions.pinned((rec or {}).get("runtime_pin"))
    if named:
        return named
    row = comfy_revisions.by_home(comfy_install.comfy_home(), db=db)
    return row["name"] if row else None


def _supplied(view: dict, mod: Optional[dict]) -> set[tuple]:
    """``(node, input)`` pairs okuro fills at the run with a file of its own:
    a Recipe component (linked, then listed) or a person's file (a port)."""
    from okuro.ai_models import recipes as R
    from okuro.inference.recipe_components import _items, _loader_targets

    graph, imap = view.get("graph") or {}, view.get("input_map") or {}
    out: set[tuple] = set()
    for value in ((view.get("components") or {}).values()):
        for item in _items(value):
            out |= {(n, f) for n, f, _c in _loader_targets(graph, Path(item["name"]).name)}
    slots = set(R.PICTURE_SLOTS)
    for port, spec in (R.file_ports(mod) if mod else {}).items():
        slots |= set(R.port_slots(port, spec)[1])
    for slot in slots & set(imap):
        t = imap[slot]
        pairs = t if (isinstance(t, list) and t and isinstance(t[0], (list, tuple))) else [t]
        out |= {(str(p[0]), str(p[1])) for p in pairs if isinstance(p, (list, tuple))
                and len(p) == 2}
    return out


def dry_check(rec: dict, *, revision: Optional[str] = None, db=None) -> dict:
    """ADVICE for a comfy-graph Recipe (a stored version or an unsaved draft
    dict): each declared mode's graph, filled with each quality's settings
    as a run fills them, checked against ``revision``'s stored snapshot
    (default :func:`revision_for`). Lease-free; writes nothing; refuses
    nothing. ``{ok, revision, snapshot, schema, modes: {mode: {ok, problems,
    notes}}, record_as, advice}`` — ``ok`` None when there is nothing to
    check against (no revision, no snapshot), with the reason."""
    from okuro.ai_models import recipes as R
    from okuro.inference import comfy_revisions as CR
    from okuro.inference import comfy_snapshot as CS
    from okuro.media.module_runner import fill_graph

    out: dict = {"recipe": f"{rec.get('id') or '(draft)'} v{rec.get('version')}",
                 "advice": ADVICE}
    if rec.get("runner") != "comfy-graph":
        return {**out, "ok": None, "why": f"a {rec.get('runner')} Recipe has no graph to check"}
    name = revision or revision_for(rec, db=db)
    row = CR.get(name, db=db) if name else None
    if row is None:
        return {**out, "ok": None, "why": (f"no ComfyUI revision {name!r} here" if name else
                                           "no ComfyUI revision is known here")}
    try:
        doc = CS.load(Path(row["home"]))
    except CS.SnapshotError as exc:
        return {**out, "ok": None, "revision": name,
                "why": f"{name}'s capability snapshot cannot be read ({exc})"}
    if not doc or not isinstance(doc.get("object_info"), dict):
        return {**out, "ok": None, "revision": name,
                "why": f"{name} has no stored capability snapshot yet (it is taken when its "
                       f"runtime starts) — nothing to check against"}
    info = doc["object_info"]
    version = ((doc.get("system_stats") or {}).get("system") or {}).get("comfyui_version")
    schema = (f"{name} capability snapshot taken {doc.get('taken_at')} ({len(info)} node "
              f"classes{', ComfyUI ' + str(version) if version else ''})")
    mod = R.get_module(str(rec.get("module") or ""), db=db)
    modes: dict = {}
    for mode in R.declared_modes(rec, mod, db=db):
        try:
            view = R.for_mode(rec, mode)
        except R.RecipeError as exc:
            modes[mode] = {"ok": False, "problems": [str(exc)], "notes": []}
            continue
        supplied = _supplied(view, mod)
        problems: list[str] = []
        notes: list[str] = []
        for q in R.QUALITIES:
            try:
                filled = fill_graph(view, quality=q, words="", seed=0, user={},
                                    port_values={}, engine=str(rec.get("model_ref") or ""),
                                    positive="")
            except Exception as exc:  # noqa: BLE001 — advice: say what failed, never raise
                problems.append(f"{q}: the graph could not be filled ({exc})")
                continue
            p, n = check_graph(filled, info, input_map=view.get("input_map"), supplied=supplied,
                               registered=view.get("graph") or {})
            problems += [f"{q}: {x}" for x in p]
            notes += n
        problems = list(dict.fromkeys(problems))
        modes[mode] = {"ok": not problems, "problems": problems,
                       "notes": list(dict.fromkeys(notes))}
    at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {**out, "ok": all(m["ok"] for m in modes.values()) if modes else None,
            "revision": name, "schema": schema,
            "snapshot": {"taken_at": doc.get("taken_at"), "classes": len(info),
                         "freshness": CS.freshness(doc, Path(row["home"]))},
            "modes": modes,
            "record_as": {m: {"ok": v["ok"], "schema": schema, "at": at,
                              "problems": v["problems"]} for m, v in modes.items()}}


__all__ = ["ADVICE", "check_graph", "dry_check", "revision_for"]
