# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Where the ComfyUI node catalogue for a harvest comes from WITHOUT
#          starting ComfyUI (owner decision V2, memory 84c2c23d): (1) the
#          object_info CACHE keyed by the Recipe's runtime_pin (ComfyUI
#          version), written whenever a caller already has a running ComfyUI
#          (refresh_cache — GET only, never a start); (2) with no cache, the
#          node catalogue DERIVED FROM THE INSTALLED ComfyUI'S SOURCE (AST of
#          nodes.py, comfy_extras/*, custom_nodes/* — legacy INPUT_TYPES dicts
#          and v3 io.Schema inputs), only when the installed version is the
#          pinned one. Both yield object_info-shaped entries, so one converter
#          (widget_inputs) turns either into ParamSpec fields.
# index: pin_home / pin_version / pin_key · cache_dir / load_cache / store_cache / refresh_cache
#        class SourceCatalog (AST: legacy INPUT_TYPES + v3 define_schema; by_origin = all)
#        catalog_for(runtime_pin) -> (lookup, source label) · widget_inputs(entry)
# AGENT_HEADER_END -->
"""ComfyUI node catalogue for harvest (no ComfyUI start, ever)."""

from __future__ import annotations

import ast
import json
import logging
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Optional

log = logging.getLogger("okuro.ai_models.levers.object_info")

#: object_info widget types -> ParamSpec type. Every other type name
#: (MODEL, CLIP, IMAGE, LATENT, a custom socket …) is a LINK, not a widget.
WIDGET_TYPES = {"INT": "int", "FLOAT": "float", "BOOLEAN": "bool", "STRING": "text",
                "COMBO": "choice"}
#: v3 ``io.<X>.Input`` -> object_info type name.
_V3_TYPES = {"Int": "INT", "Float": "FLOAT", "Boolean": "BOOLEAN", "String": "STRING",
             "Combo": "COMBO"}


class CatalogError(RuntimeError):
    """No node catalogue for this runtime pin (no cache, installed version differs)."""


# --- pin -> key ------------------------------------------------------------------

def installed_version(home: Optional[Path] = None) -> Optional[str]:
    """``__version__`` of the installed ComfyUI (comfyui_version.py), or None."""
    if home is None:
        from okuro.inference.comfy_install import comfy_home

        home = comfy_home()
    f = Path(home) / "comfyui_version.py"
    try:
        m = re.search(r"__version__\s*=\s*['\"]([^'\"]+)['\"]", f.read_text(encoding="utf-8"))
    except OSError:
        return None
    return m.group(1) if m else None


def pin_home(runtime_pin: Optional[dict], home: Optional[Path] = None) -> Path:
    """The ComfyUI home a Recipe's runs use: ``home`` when given, else the
    revision its pin names (``runtime_pin.comfyui_revision`` —
    inference/comfy_revisions; unknown / retired raises CatalogError), else
    the installed one."""
    if home is not None:
        return Path(home)
    from okuro.inference import comfy_revisions

    try:
        rev = comfy_revisions.home_for_pin(runtime_pin)
    except comfy_revisions.RevisionError as exc:
        raise CatalogError(str(exc)) from exc
    if rev is not None:
        return rev
    from okuro.inference.comfy_install import comfy_home

    return comfy_home()


def pin_version(runtime_pin: Optional[dict], *, home: Optional[Path] = None) -> Optional[str]:
    """The ComfyUI version a Recipe pins (``runtime_pin.comfyui``). A Recipe
    with no version pin runs on the installed ComfyUI — or on the revision
    its pin names — so its version is that home's."""
    home = pin_home(runtime_pin, home)
    v = str((runtime_pin or {}).get("comfyui") or "").strip()
    return v or installed_version(home)


def pin_key(runtime_pin: Optional[dict], *, home: Optional[Path] = None) -> str:
    """The cache key of a runtime pin: ``comfyui-<version>``. The custom-node
    packs are pinned per install by commit (inference/comfy_nodes.RUNTIME_PACKS),
    so the ComfyUI version names the catalogue."""
    v = pin_version(runtime_pin, home=home)
    if not v:
        raise CatalogError("no ComfyUI version: the Recipe pins none and none is installed")
    return f"comfyui-{v}"


# --- the cache ---------------------------------------------------------------------

def cache_dir() -> Path:
    from okuro.db.engine import okuro_home

    return okuro_home() / "cache" / "object_info"


def _cache_file(key: str, directory: Optional[Path]) -> Path:
    return Path(directory or cache_dir()) / f"{key}.json"


def load_cache(key: str, *, directory: Optional[Path] = None) -> Optional[dict]:
    """``{"key", "fetched_at", "endpoint", "nodes": {class: entry}}`` or None."""
    f = _cache_file(key, directory)
    try:
        doc = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) and isinstance(doc.get("nodes"), dict) else None


def store_cache(key: str, nodes: dict, *, endpoint: str = "",
                directory: Optional[Path] = None) -> Path:
    """Write the whole /object_info of one ComfyUI version (atomic)."""
    from datetime import datetime, timezone

    f = _cache_file(key, directory)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps({"key": key, "endpoint": endpoint, "nodes": nodes,
                               "fetched_at": datetime.now(timezone.utc).isoformat()}),
                   encoding="utf-8")
    tmp.replace(f)
    return f


def refresh_cache(endpoint: str, *, http_get: Optional[Callable[[str], Any]] = None,
                  directory: Optional[Path] = None) -> dict:
    """Cache the /object_info of an ALREADY RUNNING ComfyUI at ``endpoint``.

    GET only (``/system_stats`` for its version, then ``/object_info``); it
    never starts anything — a ComfyUI that is down is an error here, not a
    start. Returns ``{key, path, nodes}``."""
    if http_get is None:
        import httpx

        def http_get(url):  # noqa: E306 — tiny default
            r = httpx.get(url, timeout=30.0)
            r.raise_for_status()
            return r.json()
    ep = endpoint.rstrip("/")
    stats = http_get(f"{ep}/system_stats") or {}
    version = str(((stats.get("system") or {}).get("comfyui_version")) or "").strip()
    if not version:
        raise CatalogError(f"{ep}/system_stats names no comfyui_version")
    nodes = http_get(f"{ep}/object_info")
    if not isinstance(nodes, dict) or not nodes:
        raise CatalogError(f"{ep}/object_info returned no nodes")
    key = f"comfyui-{version}"
    path = store_cache(key, nodes, endpoint=ep, directory=directory)
    return {"key": key, "path": str(path), "nodes": len(nodes)}


# --- the source-derived catalogue -------------------------------------------------

class _Unknown:
    """An expression the AST reader cannot evaluate (a runtime list, a call)."""

    def __repr__(self) -> str:   # pragma: no cover — debugging aid
        return "<unknown>"


UNKNOWN = _Unknown()
#: class attributes ComfyUI resolves at runtime -> the module constant behind them
_ALIASES = {"SAMPLERS": "SAMPLER_NAMES", "SCHEDULERS": "SCHEDULER_NAMES"}


class _Eval:
    """A tiny literal evaluator over module constants (no code is run)."""

    def __init__(self, consts: dict):
        self.consts = consts

    def __call__(self, node) -> Any:
        try:
            return self._ev(node)
        except Exception:  # noqa: BLE001 — anything odd is simply unknown
            return UNKNOWN

    def _ev(self, n):
        if isinstance(n, ast.Constant):
            return n.value
        if isinstance(n, (ast.List, ast.Tuple)):
            vals = [self._ev(e) for e in n.elts]
            return vals if isinstance(n, ast.List) else tuple(vals)
        if isinstance(n, ast.Dict):
            return {self._ev(k): self._ev(v) for k, v in zip(n.keys, n.values) if k is not None}
        if isinstance(n, ast.Name):
            return self.consts.get(n.id, UNKNOWN)
        if isinstance(n, ast.Attribute):
            if isinstance(n.value, ast.Name) and n.value.id == "IO":
                # comfy.comfy_types IO enum: IO.STRING == "STRING", IO.CLIP == "CLIP"
                return n.attr
            name = _ALIASES.get(n.attr, n.attr)
            return self.consts.get(name, UNKNOWN)
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub):
            v = self._ev(n.operand)
            return -v if isinstance(v, (int, float)) else UNKNOWN
        if isinstance(n, ast.BinOp):
            a, b = self._ev(n.left), self._ev(n.right)
            if UNKNOWN in (a, b) or isinstance(a, _Unknown) or isinstance(b, _Unknown):
                return UNKNOWN
            if isinstance(n.op, ast.Add):
                return a + b
            if isinstance(n.op, ast.Mult):
                return a * b
            if isinstance(n.op, ast.Sub):
                return a - b
            return UNKNOWN
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "list" \
                and len(n.args) == 1:
            v = self._ev(n.args[0])
            return list(v) if isinstance(v, (list, tuple, dict)) else UNKNOWN
        return UNKNOWN


def _module_consts(tree: ast.Module, ev: _Eval) -> dict:
    out = {}
    for st in tree.body:
        if isinstance(st, ast.Assign) and len(st.targets) == 1 \
                and isinstance(st.targets[0], ast.Name):
            v = ev(st.value)
            if not isinstance(v, _Unknown):
                out[st.targets[0].id] = v
    return out


def _clean(v):
    """JSON-safe: drop unknowns inside lists/dicts."""
    if isinstance(v, _Unknown):
        return None
    if isinstance(v, (list, tuple)):
        return [x for x in (_clean(e) for e in v) if x is not None]
    if isinstance(v, dict):
        return {str(k): _clean(x) for k, x in v.items() if not isinstance(x, _Unknown)}
    return v


def _legacy_spec(v) -> Optional[list]:
    """One INPUT_TYPES value -> an object_info spec ``[TYPE|options, {opts}]``."""
    if not isinstance(v, tuple) or not v:
        return None
    head = v[0]
    opts = v[1] if len(v) > 1 and isinstance(v[1], dict) else {}
    if isinstance(head, list):
        return [_clean(head), _clean(opts)]
    if isinstance(head, str):
        return [head, _clean(opts)]
    # a runtime list (folder listing, an enum): a COMBO whose options only a
    # live ComfyUI knows
    return ["COMBO", {**_clean(opts), "options": None}]


def _return_dict(fn: ast.FunctionDef, ev: _Eval) -> Optional[dict]:
    local = dict(ev.consts)
    lev = _Eval(local)
    for st in ast.walk(fn):
        if isinstance(st, ast.Assign) and len(st.targets) == 1 \
                and isinstance(st.targets[0], ast.Name):
            v = lev(st.value)
            if not isinstance(v, _Unknown):
                local[st.targets[0].id] = v
    for st in ast.walk(fn):
        if isinstance(st, ast.Return) and st.value is not None:
            v = lev(st.value)
            if isinstance(v, dict):
                return v
    return None


def _v3_inputs(call: ast.Call, ev: _Eval) -> tuple[dict, dict]:
    """``io.Schema(..., inputs=[io.Int.Input("x", default=…), …])`` ->
    (required, optional) object_info input groups."""
    req: dict = {}
    opt: dict = {}
    inputs = next((k.value for k in call.keywords if k.arg == "inputs"), None)
    if not isinstance(inputs, (ast.List, ast.Tuple)):
        return req, opt
    for el in inputs.elts:
        if not (isinstance(el, ast.Call) and isinstance(el.func, ast.Attribute)
                and el.func.attr == "Input" and el.args):
            continue
        name = ev(el.args[0])
        if not isinstance(name, str):
            continue
        owner = el.func.value
        tname = owner.attr if isinstance(owner, ast.Attribute) else (
            owner.id if isinstance(owner, ast.Name) else "")
        kw = {k.arg: ev(k.value) for k in el.keywords if k.arg}
        typ = _V3_TYPES.get(tname, tname or "UNKNOWN")
        opts = {k: _clean(kw[k]) for k in ("default", "min", "max", "step", "tooltip")
                if k in kw and not isinstance(kw[k], _Unknown)}
        if typ == "COMBO":
            o = kw.get("options")
            opts["options"] = _clean(o) if isinstance(o, (list, tuple)) else None
        group = opt if kw.get("optional") is True else req
        group[name] = [typ, opts]
    return req, opt


class SourceCatalog:
    """Node catalogue read from a ComfyUI install's SOURCE (no import, no
    start). ``get(class_type)`` -> an object_info-shaped entry or None.
    Core files first; custom_nodes only when a class is not in core."""

    def __init__(self, home: Path):
        self.home = Path(home)
        self._nodes: dict[str, dict] = {}
        self._consts: dict = {}
        self._custom_read = False
        self._read_constants()
        files = [self.home / "nodes.py", *sorted((self.home / "comfy_extras").glob("*.py"))]
        for f in files:
            self._read_file(f)
        self._core = frozenset(self._nodes)

    def _parse(self, f: Path) -> Optional[ast.Module]:
        try:
            return ast.parse(f.read_text(encoding="utf-8", errors="replace"))
        except (OSError, SyntaxError, ValueError):
            return None

    def _read_constants(self) -> None:
        for rel in ("nodes.py", "comfy/samplers.py"):
            tree = self._parse(self.home / rel)
            if tree is not None:
                # two passes: SAMPLER_NAMES = KSAMPLER_NAMES + [...] needs the first
                for _ in range(2):
                    self._consts.update(_module_consts(tree, _Eval(self._consts)))

    def _read_file(self, f: Path) -> None:
        tree = self._parse(f)
        if tree is None:
            return
        consts = dict(self._consts)
        consts.update(_module_consts(tree, _Eval(consts)))
        ev = _Eval(consts)
        mapping: dict[str, str] = {}
        for st in tree.body:
            if isinstance(st, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == "NODE_CLASS_MAPPINGS"
                    for t in st.targets) and isinstance(st.value, ast.Dict):
                for k, v in zip(st.value.keys, st.value.values):
                    if isinstance(k, ast.Constant) and isinstance(v, ast.Name):
                        mapping[v.id] = str(k.value)
        for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
            entry = self._class_entry(cls, ev)
            if entry is None:
                continue
            node_id = entry.pop("_node_id", None) or mapping.get(cls.name) or cls.name
            self._nodes.setdefault(node_id, entry)

    def _class_entry(self, cls: ast.ClassDef, ev: _Eval) -> Optional[dict]:
        # class-level constants (``upscale_methods = [...]`` read as
        # ``s.upscale_methods`` inside INPUT_TYPES)
        own = {st.targets[0].id: ev(st.value) for st in cls.body
               if isinstance(st, ast.Assign) and len(st.targets) == 1
               and isinstance(st.targets[0], ast.Name)}
        own = {k: v for k, v in own.items() if not isinstance(v, _Unknown)}
        if own:
            ev = _Eval({**ev.consts, **own})
        for fn in cls.body:
            if not isinstance(fn, ast.FunctionDef):
                continue
            if fn.name == "INPUT_TYPES":
                d = _return_dict(fn, ev)
                if d is None:
                    return {"input": {}, "partial": True, "source_file": True}
                inp = {}
                for group in ("required", "optional"):
                    g = d.get(group)
                    if isinstance(g, dict):
                        inp[group] = {str(k): s for k, s in
                                      ((k, _legacy_spec(v)) for k, v in g.items()) if s}
                return {"input": inp}
            if fn.name == "define_schema":
                for call in (n for n in ast.walk(fn) if isinstance(n, ast.Call)):
                    f = call.func
                    if isinstance(f, ast.Attribute) and f.attr == "Schema" or \
                            isinstance(f, ast.Name) and f.id == "Schema":
                        kw = {k.arg: ev(k.value) for k in call.keywords if k.arg}
                        req, opt = _v3_inputs(call, ev)
                        e = {"input": {"required": req, "optional": opt}}
                        if isinstance(kw.get("node_id"), str):
                            e["_node_id"] = kw["node_id"]
                        if isinstance(kw.get("description"), str):
                            e["description"] = kw["description"]
                        return e
        return None

    def _read_custom(self) -> None:
        self._custom_read = True
        root = self.home / "custom_nodes"
        if not root.is_dir():
            return
        for f in sorted(root.rglob("*.py")):
            parts = set(f.relative_to(root).parts)
            if parts & {".git", "tests", "test", "node_modules", "__pycache__", "web"}:
                continue
            self._read_file(f)

    def get(self, class_type: str) -> Optional[dict]:
        if class_type not in self._nodes and not self._custom_read:
            self._read_custom()
        return self._nodes.get(class_type)

    def by_origin(self) -> dict[str, dict[str, dict]]:
        """Every node class the source defines: ``{"core": {id: entry},
        "custom_nodes": {id: entry}}`` (custom_nodes read now if not yet) —
        the whole catalogue, for the infrastructure map (inference/infra_map)."""
        if not self._custom_read:
            self._read_custom()
        return {"core": {k: v for k, v in self._nodes.items() if k in self._core},
                "custom_nodes": {k: v for k, v in self._nodes.items() if k not in self._core}}


@lru_cache(maxsize=4)
def _source_catalog(home: str, version: str) -> SourceCatalog:   # noqa: ARG001 — cache key
    return SourceCatalog(Path(home))


def catalog_for(runtime_pin: Optional[dict], *, home: Optional[Path] = None,
                directory: Optional[Path] = None
                ) -> tuple[Callable[[str], Optional[dict]], str]:
    """``(lookup(class_type) -> entry|None, source label)`` for a runtime pin.

    The cache for the pinned version first (``object_info@comfyui-<v>``);
    else the installed ComfyUI's source when it IS the pinned version
    (``comfy_source@comfyui-<v>``) — the home of the revision the pin names,
    when it names one. Never contacts or starts ComfyUI."""
    home = pin_home(runtime_pin, home)
    key = pin_key(runtime_pin, home=home)
    doc = load_cache(key, directory=directory)
    if doc is not None:
        nodes = doc["nodes"]
        return nodes.get, f"object_info@{key}"
    have = installed_version(home)
    want = key.split("-", 1)[1]
    if have != want:
        raise CatalogError(f"no object_info cached for {key} and the installed ComfyUI is "
                           f"{have or 'missing'} — refresh the cache from a running "
                           f"ComfyUI {want}")
    cat = _source_catalog(str(home), want)
    return cat.get, f"comfy_source@{key}"


def widget_inputs(entry: Optional[dict]) -> dict[str, dict]:
    """The WIDGET inputs of one object_info entry: ``{input: {type, min, max,
    step, default, options, description}}`` (ParamSpec field names). Links
    (MODEL, IMAGE …) are left out."""
    out: dict[str, dict] = {}
    inputs = (entry or {}).get("input") or {}
    for group in ("required", "optional"):
        for name, spec in (inputs.get(group) or {}).items():
            if not isinstance(spec, (list, tuple)) or not spec:
                continue
            head = spec[0]
            opts = spec[1] if len(spec) > 1 and isinstance(spec[1], dict) else {}
            if isinstance(head, list):
                t, options = "choice", list(head)
            elif isinstance(head, str) and head in WIDGET_TYPES:
                t = WIDGET_TYPES[head]
                options = opts.get("options") if t == "choice" else None
                if t == "choice" and options is not None:
                    options = list(options)
            else:
                continue
            row = {"type": t, "default": opts.get("default"),
                   "description": str(opts.get("tooltip") or "")}
            if t in ("int", "float"):
                for k in ("min", "max", "step"):
                    v = opts.get(k)
                    row[k] = v if isinstance(v, (int, float)) and not isinstance(v, bool) else None
            if t == "choice":
                row["options"] = options
            out[name] = row
    return out


__all__ = ["CatalogError", "WIDGET_TYPES", "installed_version", "pin_version", "pin_key",
           "cache_dir", "load_cache", "store_cache", "refresh_cache", "SourceCatalog",
           "catalog_for", "widget_inputs"]
