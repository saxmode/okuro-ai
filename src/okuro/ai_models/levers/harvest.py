# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: HARVEST (Recipe levers plan 74c10a6a §2a, wave W1): every adapter
#          turns one backend's parameter schema into ParamSpec rows, and
#          harvest_recipe picks the adapter for a Recipe version from its
#          runner (the runner contract's source map). harvest_and_store
#          freezes the rows into a Recipe version's `harvest` group — in place
#          on a DRAFT, else as a NEW draft version (tested / live versions are
#          immutable, recipes.py write). Nothing here starts ComfyUI, submits a
#          graph, loads a model or touches a GPU.
# index: HarvestError · from_graph (object_info adapter: widget inputs + input_map
#        slots) · from_openapi (HTTP OpenAPI request body) · fetch_openapi · prompt_slots (prompt.rewrite
#        placeholders) · harvest_recipe · harvest_and_store
# AGENT_HEADER_END -->
"""Harvest adapters — every backend, one row format."""

from __future__ import annotations

import re
from typing import Any, Callable, Iterable, Optional

from okuro.ai_models.levers.params import ParamSpec, make_path
from okuro.inference.comfy_registry import is_switch

class HarvestError(RuntimeError):
    """A Recipe whose parameters cannot be harvested (no source, no catalogue)."""


def _is_link(v: Any) -> bool:
    return (isinstance(v, (list, tuple)) and len(v) == 2 and isinstance(v[0], str)
            and isinstance(v[1], int))


def _inferred(value: Any) -> Optional[str]:
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    if isinstance(value, str):
        return "text"
    return None


# --- ComfyUI: a graph through object_info ------------------------------------------

def from_graph(graph: dict, input_map: Optional[dict], lookup: Callable[[str], Optional[dict]],
               source: str) -> tuple[list[ParamSpec], dict]:
    """Every widget input of every node of ``graph`` (its object_info entry via
    ``lookup``) as ``graph:<node>.<input>`` rows, plus one ``slot:<slot>`` row
    per ``input_map`` slot (bounds = the intersection of its targets).

    A node whose class the catalogue does not know still yields its literal
    graph values (type inferred, no bounds) and is named in the report's
    ``unknown_classes``. Returns ``(rows, report)``."""
    from okuro.ai_models.levers.object_info import widget_inputs

    rows: list[ParamSpec] = []
    by_path: dict[str, ParamSpec] = {}
    unknown: set[str] = set()
    for nid in sorted(graph, key=lambda k: (len(str(k)), str(k))):
        node = graph[nid] or {}
        ct = str(node.get("class_type") or "")
        values = node.get("inputs") or {}
        entry = lookup(ct) if ct else None
        if entry is None:
            unknown.add(ct)
            widgets = {k: {"type": _inferred(v), "description":
                           f"{ct} is not in the node catalogue ({source}); type read "
                           f"from the graph value"}
                       for k, v in values.items() if not _is_link(v) and _inferred(v)}
        else:
            widgets = widget_inputs(entry)
        for inp, w in widgets.items():
            if _is_link(values.get(inp)):
                continue          # converted to a socket in this graph
            spec = ParamSpec(name=inp, type=w["type"], path=make_path("graph", str(nid), inp),
                             source=source, min=w.get("min"), max=w.get("max"),
                             step=w.get("step"), default=w.get("default"),
                             options=w.get("options"),
                             description=w.get("description") or f"{ct}.{inp}")
            rows.append(spec)
            by_path[spec.path] = spec
    slots = 0
    for slot, target in (input_map or {}).items():
        targets = target if (isinstance(target, list) and target
                             and isinstance(target[0], (list, tuple))) else [target]
        specs, bypass = [], False
        for t in targets:
            if not (isinstance(t, (list, tuple)) and len(t) == 2):
                continue
            if t[1] == "@bypass":
                bypass = True
                continue
            if is_switch(t[1]):
                continue                  # an optional port's switch: not a lever
            s = by_path.get(make_path("graph", str(t[0]), str(t[1])))
            if s is not None:
                specs.append(s)
        names = ", ".join(f"{t[0]}.{t[1]}" for t in targets
                          if isinstance(t, (list, tuple)) and len(t) == 2)
        if bypass and not specs:
            rows.append(ParamSpec(name=slot, type="bool", path=make_path("slot", slot),
                                  source=source, default=None,
                                  description=f"input_map slot: node on/off ({names})"))
            slots += 1
            continue
        if not specs:
            continue
        first = specs[0]
        lo = [s.min for s in specs if s.min is not None]
        hi = [s.max for s in specs if s.max is not None]
        opts = None
        if first.type == "choice":
            known = [s.options for s in specs if s.options is not None]
            if known:
                opts = [o for o in known[0] if all(o in k for k in known[1:])]
        rows.append(ParamSpec(
            name=slot, type=first.type, path=make_path("slot", slot), source=source,
            min=max(lo) if lo else None, max=min(hi) if hi else None, step=first.step,
            default=first.default, options=opts,
            description=f"input_map slot -> {names}"
                        + (f" · {first.description}" if first.description else "")))
        slots += 1
    report = {"nodes": len(graph), "graph_rows": len(by_path), "slot_rows": slots,
              "unknown_classes": sorted(c for c in unknown if c)}
    return rows, report


# --- HTTP services: OpenAPI ----------------------------------------------------------

_OA_TYPES = {"integer": "int", "number": "float", "boolean": "bool", "string": "text"}


def _resolve(doc: dict, schema: dict, depth: int = 0) -> dict:
    while isinstance(schema, dict) and "$ref" in schema and depth < 20:
        ref = str(schema["$ref"])
        if not ref.startswith("#/"):
            return {}
        node: Any = doc
        for part in ref[2:].split("/"):
            node = (node or {}).get(part) if isinstance(node, dict) else None
        schema = node or {}
        depth += 1
    if isinstance(schema, dict) and schema.get("allOf"):
        merged: dict = {"properties": {}}
        for sub in schema["allOf"]:
            r = _resolve(doc, sub, depth + 1)
            merged["properties"].update(r.get("properties") or {})
            for k, v in r.items():
                if k != "properties":
                    merged.setdefault(k, v)
        return merged
    if isinstance(schema, dict) and (schema.get("anyOf") or schema.get("oneOf")):
        # Optional[X] in FastAPI = anyOf[X, null]: take the first non-null
        for sub in schema.get("anyOf") or schema.get("oneOf"):
            r = _resolve(doc, sub, depth + 1)
            if r.get("type") != "null":
                return {**{k: v for k, v in schema.items() if k not in ("anyOf", "oneOf")}, **r}
    return schema if isinstance(schema, dict) else {}


def from_openapi(doc: dict, path: str, method: str = "post", *, service: str,
                 max_depth: int = 2) -> list[ParamSpec]:
    """The JSON request body of ``method path`` in an OpenAPI document as
    ``body:<field>`` rows (nested objects flattened with dots, up to
    ``max_depth``). Source ``openapi@<service>``."""
    op = (((doc or {}).get("paths") or {}).get(path) or {}).get(method.lower())
    if not op:
        raise HarvestError(f"openapi@{service}: no {method.upper()} {path}")
    body = (((op.get("requestBody") or {}).get("content") or {})
            .get("application/json") or {}).get("schema")
    if not body:
        return []
    source = f"openapi@{service}"
    rows: list[ParamSpec] = []

    def walk(schema: dict, prefix: str, depth: int) -> None:
        s = _resolve(doc, schema)
        for name, sub in (s.get("properties") or {}).items():
            r = _resolve(doc, sub)
            dotted = f"{prefix}{name}"
            if r.get("type") == "object" and r.get("properties") and depth < max_depth:
                walk(r, dotted + ".", depth + 1)
                continue
            if "enum" in r:
                t, opts = "choice", list(r["enum"])
            elif r.get("type") in _OA_TYPES:
                t, opts = _OA_TYPES[r["type"]], None
            else:
                continue              # arrays / free objects are not one control
            rows.append(ParamSpec(
                name=name, type=t, path=make_path("body", dotted), source=source,
                min=r.get("minimum") if t in ("int", "float") else None,
                max=r.get("maximum") if t in ("int", "float") else None,
                step=r.get("multipleOf") if t in ("int", "float") else None,
                default=r.get("default"), options=opts,
                description=str(r.get("description") or r.get("title") or "")))

    walk(body, "", 1)
    return rows


def fetch_openapi(base_url: str, *, http_get: Optional[Callable[[str], Any]] = None
                  ) -> Optional[dict]:
    """``GET <base>/openapi.json`` -> the document, or None when the service
    publishes none (404 / not JSON)."""
    url = base_url.rstrip("/") + "/openapi.json"
    try:
        if http_get is not None:
            doc = http_get(url)
        else:
            import httpx

            r = httpx.get(url, timeout=10.0)
            if r.status_code != 200:
                return None
            doc = r.json()
    except Exception:  # noqa: BLE001 — none published
        return None
    return doc if isinstance(doc, dict) and doc.get("paths") else None


# --- prompt templates -----------------------------------------------------------------

_PLACEHOLDER = re.compile(r"\{([^{}]+)\}")
_TEMPLATE_KEYS = ("template", "prefix", "suffix", "add", "scaffold")


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _template_strings(node: Any, key: str = "") -> Iterable[str]:
    if isinstance(node, str):
        if any(k in key for k in _TEMPLATE_KEYS):
            yield node
    elif isinstance(node, dict):
        for k, v in node.items():
            yield from _template_strings(v, str(k) if not key else f"{key}.{k}")
    elif isinstance(node, list):
        for v in node:
            yield from _template_strings(v, key)


def prompt_slots(prompt: Optional[dict]) -> list[ParamSpec]:
    """Placeholders of the Recipe's ``prompt.rewrite`` templates as
    ``prompt:<slot>`` rows. ``{camera: a | b | c}`` -> a choice of a, b, c;
    ``{subject as seen in the picture}`` -> text. ``{words}`` (the run's own
    words) is not a lever."""
    rewrite = (prompt or {}).get("rewrite") or {}
    rows: dict[str, ParamSpec] = {}
    for text in _template_strings(rewrite):
        for m in _PLACEHOLDER.finditer(text):
            body = m.group(1).strip()
            label, sep, rest = body.partition(":")
            name = _slug(label)
            if not name or name == "words" or name in rows:
                continue
            opts = [o.strip() for o in rest.split("|")] if sep and "|" in rest else None
            rows[name] = ParamSpec(
                name=name, type="choice" if opts else "text", path=make_path("prompt", name),
                source="prompt_template", options=opts, default=None,
                description=body if not opts else f"{label.strip()}: one of the template's options")
    return list(rows.values())


# --- one Recipe version --------------------------------------------------------------

def harvest_recipe(recipe: dict, *, lookup: Optional[Callable] = None,
                   source: Optional[str] = None) -> tuple[list[dict], dict]:
    """ParamSpec rows of one Recipe version, from the source its runner
    declares (runner_params.source_for). ``lookup`` / ``source`` inject a node
    catalogue (tests); default = object_info.catalog_for(runtime_pin).
    Returns ``(rows as dicts, report)``."""
    from okuro.ai_models.levers import runner_params as RP

    module, runner = recipe.get("module"), recipe.get("runner")
    kind = RP.source_for(module, runner)
    if kind is None:
        raise HarvestError(f"{recipe.get('id')}: runner {runner!r} in Module {module!r} "
                           f"declares no ParamSpec source (runner contract)")
    report: dict = {"recipe_id": recipe.get("id"), "version": recipe.get("version"),
                    "runner": runner, "adapter": kind}
    rows: list[ParamSpec] = []
    if kind == "object_info":
        if (recipe.get("graphs") or {}) and not recipe.get("graph"):
            return _harvest_per_mode(recipe, lookup=lookup, source=source)
        graph, imap = recipe.get("graph") or {}, recipe.get("input_map") or {}
        from okuro.inference.comfy_registry import MarkerError, resolve_markers

        try:
            imap = resolve_markers(graph, imap)        # P2: a marker slot is a slot
        except MarkerError as exc:
            raise HarvestError(str(exc)) from exc
        if lookup is None:
            from okuro.ai_models.levers.object_info import CatalogError, catalog_for

            try:
                lookup, source = catalog_for(recipe.get("runtime_pin") or {})
            except CatalogError as exc:
                raise HarvestError(str(exc)) from exc
        g_rows, g_rep = from_graph(graph, imap, lookup, source or "object_info")
        rows += g_rows
        report.update(g_rep, catalogue=source)
    elif kind == "request_template":
        from okuro.inference.runtime_http import harvest_rows

        rows += harvest_rows(recipe)
        report["request_settings"] = len(rows)
    else:
        rows += RP.PARAMS[module]
        report["declared"] = len(RP.PARAMS[module])
    p_rows = prompt_slots(recipe.get("prompt"))
    rows += p_rows
    report["prompt_rows"] = len(p_rows)
    report["rows"] = len(rows)
    from okuro.ai_models.levers.params import check_rows

    return check_rows(rows), report


def _harvest_per_mode(recipe: dict, *, lookup: Optional[Callable],
                      source: Optional[str]) -> tuple[list[dict], dict]:
    """A Recipe with a graph PER MODE: every mode's graph harvested as the
    one-graph Recipe it is, rows merged by path (the first mode's row wins a
    shared path). ``report.modes`` = each mode's own report."""
    rows: dict[str, dict] = {}
    report: dict = {"recipe_id": recipe.get("id"), "version": recipe.get("version"),
                    "runner": recipe.get("runner"), "adapter": "object_info", "modes": {}}
    for mode, entry in (recipe.get("graphs") or {}).items():
        one = {**recipe, "graphs": {}, "graph": entry.get("graph") or {},
               "input_map": entry.get("input_map") or {}}
        m_rows, m_rep = harvest_recipe(one, lookup=lookup, source=source)
        report["modes"][mode] = m_rep
        for r in m_rows:
            rows.setdefault(r["path"], r)
    report["rows"] = len(rows)
    return list(rows.values()), report


def harvest_and_store(recipe_id: str, version: Optional[int] = None, *, dry_run: bool = False,
                      db=None, lookup: Optional[Callable] = None, source: Optional[str] = None,
                      created_by: str = "harvest") -> dict:
    """Harvest one Recipe version and freeze the rows into its ``harvest``.

    A DRAFT is rewritten in place. A tested / live / retired version is
    immutable (recipes.write refuses it), so its harvest lands in a NEW draft
    version that copies every group of the harvested one (lineage
    ``harvest_of``). ``dry_run`` writes nothing. Returns ``{rows, report,
    written: {id, version, mode: in_place|new_draft} | None}``."""
    from okuro.ai_models import recipes as R

    rec = R.get(recipe_id, version, db=db)
    if rec is None:
        raise HarvestError(f"no recipe {recipe_id}" + (f" v{version}" if version is not None
                                                       else ""))
    rows, report = harvest_recipe(rec, lookup=lookup, source=source)
    out = {"rows": rows, "report": report, "written": None,
           "would_write": "in_place" if rec["status"] == R.DRAFT else "new_draft"}
    if dry_run:
        return out
    groups = {k: rec.get(k) for k in R.RECIPE_GROUPS if k not in ("harvest", "levers")}
    draft = {"module": rec["module"], "model_ref": rec["model_ref"], "runner": rec["runner"],
             **groups, "harvest": rows, "levers": rec.get("levers") or []}
    if rec["status"] == R.DRAFT:
        draft["version"] = rec["version"]
        row = R.write(draft, db=db, created_by=created_by, auto_harvest=False)
        out["written"] = {"id": row["id"], "version": row["version"], "mode": "in_place"}
    else:
        draft["levers"] = []          # levers are curated per version; a new draft starts empty
        draft["lineage"] = {**(rec.get("lineage") or {}),
                            "harvest_of": {"version": rec["version"], "status": rec["status"]}}
        row = R.write(draft, db=db, created_by=created_by, auto_harvest=False)
        out["written"] = {"id": row["id"], "version": row["version"], "mode": "new_draft"}
    return out


__all__ = ["HarvestError", "from_graph",
           "from_openapi", "fetch_openapi", "prompt_slots", "harvest_recipe",
           "harvest_and_store"]
