# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: ParamSpec — the ONE parameter-row format every harvest adapter
#          produces, whatever the backend (Recipe levers plan 74c10a6a §2a):
#          ComfyUI /object_info, a builder's dry graph, an HTTP service's
#          OpenAPI, a Python runner's declared PARAMS, a prompt template slot.
#          `control` is derived from `type`, never chosen by a caller.
# index: TYPES / CONTROLS / PATH_KINDS · class ParamSpec (to_dict / from_dict)
#        control_for · make_path / parse_path · check_rows (store-side shape check)
# AGENT_HEADER_END -->
"""ParamSpec rows (plan §2a).

Fields, exactly the plan's: ``name type min max step default options
description path control source``.

Path forms (where a value is set):

* ``graph:<node>.<input>`` — a widget input of a node of a stored / built graph
  (node ids may carry ``:`` — ``129:98``; the input is everything after the
  FIRST ``.`` — ``108.format.codec``).
* ``slot:<slot>`` — a Recipe ``input_map`` slot (one name filling one or more
  graph inputs — what a comfy-graph run sets).
* ``runner:<kwarg>`` — a keyword argument a Python runner passes.
* ``body:<json path>`` — a field of an HTTP request body (dots = nesting).
* ``prompt:<slot>`` — a placeholder of the Recipe's ``prompt.rewrite`` template.
* ``setting:<name>`` — a ``{{setting.<name>}}`` of a runtime-http Recipe's
  request template (``settings[quality][name]``).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Iterable, Optional

#: Parameter types (plan §2a).
TYPES = ("int", "float", "bool", "choice", "text")
#: type -> UI control (derived, plan §2a: number -> slider, choice -> select,
#: bool -> toggle, text -> text).
CONTROLS = {"int": "slider", "float": "slider", "choice": "select", "bool": "toggle",
            "text": "text"}
PATH_KINDS = ("graph", "slot", "runner", "body", "prompt", "setting")
FIELDS = ("name", "type", "min", "max", "step", "default", "options", "description",
          "path", "control", "source")


class ParamSpecError(ValueError):
    """A row that is not a ParamSpec (unknown type, bad path, wrong control)."""


def control_for(type_: str) -> str:
    if type_ not in CONTROLS:
        raise ParamSpecError(f"unknown parameter type {type_!r} (known: {', '.join(TYPES)})")
    return CONTROLS[type_]


def make_path(kind: str, *parts: str) -> str:
    """``make_path('graph', '129:98', 'width')`` -> ``graph:129:98.width``."""
    if kind not in PATH_KINDS:
        raise ParamSpecError(f"unknown path kind {kind!r}")
    if kind == "graph":
        if len(parts) != 2:
            raise ParamSpecError("a graph path names node and input")
        node, inp = str(parts[0]), str(parts[1])
        if "." in node:
            raise ParamSpecError(f"node id {node!r} carries a '.'")
        return f"graph:{node}.{inp}"
    if len(parts) != 1 or not str(parts[0]):
        raise ParamSpecError(f"a {kind} path names one thing")
    return f"{kind}:{parts[0]}"


def parse_path(path: str) -> tuple[str, tuple[str, ...]]:
    """``graph:129:98.width`` -> ``("graph", ("129:98", "width"))``;
    ``slot:steps`` -> ``("slot", ("steps",))``. Raises ParamSpecError."""
    p = str(path or "")
    kind, sep, rest = p.partition(":")
    if not sep or kind not in PATH_KINDS or not rest:
        raise ParamSpecError(f"path {path!r} is not one of "
                             f"{', '.join(k + ':' for k in PATH_KINDS)}")
    if kind == "graph":
        node, dot, inp = rest.partition(".")
        if not dot or not node or not inp:
            raise ParamSpecError(f"graph path {path!r} is graph:<node>.<input>")
        return kind, (node, inp)
    return kind, (rest,)


@dataclass
class ParamSpec:
    name: str
    type: str
    path: str
    source: str
    min: Optional[float] = None
    max: Optional[float] = None
    step: Optional[float] = None
    default: Any = None
    options: Optional[list] = None
    description: str = ""
    control: str = field(default="")

    def __post_init__(self) -> None:
        derived = control_for(self.type)
        if self.control and self.control != derived:
            raise ParamSpecError(f"{self.path}: control {self.control!r} does not follow "
                                 f"type {self.type!r} ({derived})")
        self.control = derived
        parse_path(self.path)
        if self.type == "choice" and self.options is not None:
            self.options = list(self.options)

    def to_dict(self) -> dict:
        d = asdict(self)
        return {k: d[k] for k in FIELDS}

    @classmethod
    def from_dict(cls, d: dict) -> "ParamSpec":
        if not isinstance(d, dict):
            raise ParamSpecError(f"a ParamSpec row is an object, not {type(d).__name__}")
        extra = set(d) - set(FIELDS)
        if extra:
            raise ParamSpecError(f"ParamSpec {d.get('path')!r}: unknown field(s) {sorted(extra)}")
        missing = [k for k in ("name", "type", "path", "source") if not d.get(k)]
        if missing:
            raise ParamSpecError(f"ParamSpec {d.get('path')!r}: missing {missing}")
        return cls(**{k: d.get(k) for k in FIELDS if k in d})


def check_rows(rows: Iterable[Any]) -> list[dict]:
    """Store-side: every row is a ParamSpec and every path is unique.
    Returns the normalised dicts (control filled from type)."""
    out, seen = [], set()
    for r in rows or []:
        spec = r if isinstance(r, ParamSpec) else ParamSpec.from_dict(r)
        if spec.path in seen:
            raise ParamSpecError(f"harvest lists {spec.path} twice")
        seen.add(spec.path)
        out.append(spec.to_dict())
    return out


def value_fits(spec: dict, value: Any) -> Optional[str]:
    """None when ``value`` is inside the row's harvested bounds, else why not."""
    t = spec.get("type")
    if t in ("int", "float"):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return f"{spec['path']}: {value!r} is not a number"
        if t == "int" and float(value) != int(value):
            return f"{spec['path']}: {value!r} is not a whole number"
        lo, hi = spec.get("min"), spec.get("max")
        if lo is not None and value < lo:
            return f"{spec['path']}: {value!r} is below the harvested min {lo}"
        if hi is not None and value > hi:
            return f"{spec['path']}: {value!r} is above the harvested max {hi}"
        return None
    if t == "bool":
        return None if isinstance(value, bool) else f"{spec['path']}: {value!r} is not true/false"
    if t == "choice":
        opts = spec.get("options")
        if opts is not None and value not in opts:
            return f"{spec['path']}: {value!r} is not one of the harvested options"
        return None
    return None if isinstance(value, str) else f"{spec['path']}: {value!r} is not text"


__all__ = ["TYPES", "CONTROLS", "PATH_KINDS", "FIELDS", "ParamSpec", "ParamSpecError",
           "control_for", "make_path", "parse_path", "check_rows", "value_fits"]
