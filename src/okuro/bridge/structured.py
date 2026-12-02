# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Structured LLM calls — schema-bound, tool-less, typed outcome.
# index: StructuredResult | validate | extract_json | invoke_structured
# AGENT_HEADER_END -->
"""Structured LLM calls: a function, not an agent session.

Why this exists (system map 2026-09-27, classes R2 + R3). Sixteen orchestrator
stages expected a machine-readable answer but ran as full agent sessions: 165
tools, CLAUDE.md, the okuro protocol. The reviewer's critic routed its findings
through Claude Code's built-in ``ReportFindings`` tool and ended with a markdown
table — a parse failure that went to the human three times on one task. Each
stage then invented its own failure policy: the critic's parse failure became a
human click, the scorer's became a PASS, an empty critic reply became "no
findings", the clarity check failed open.

One call, one outcome type:

* the tool surface and the output schema are on the command
  (``invoke(json_schema=..., allowed_tools=...)``), not requested in prose;
* the reply is validated against the schema for EVERY provider — a CLI that
  cannot enforce the schema is checked here instead;
* a malformed reply is re-asked (bounded) before anything is returned;
* the result says which kind of failure happened. It never carries a default
  verdict: what a failure MEANS is the caller's decision, made explicitly.
"""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass, field
from typing import Any, Optional

from okuro.bridge.incomplete import refusal

TRANSPORT ="transport"   # the call itself failed (spawn, timeout, exit code)
EMPTY = "empty"           # the call succeeded and said nothing
PARSE = "parse"           # no JSON value could be read from the reply
SCHEMA = "schema"         # JSON was read but violates the schema
REFUSED = "refused"       # okuro refused the call itself (bridge.incomplete.REFUSALS:
                          # local-only, spend guard, isolation, a parameter no route
                          # honours): nothing ran, never retried; ``refused`` holds the code

_REASK = (
    "\n\nYour previous reply could not be used: {why}. Reply again with ONLY "
    "a JSON value that matches the required schema. No prose, no markdown, no "
    "tool calls."
)


@dataclass
class StructuredResult:
    ok: bool
    data: Any = None
    raw: str = ""
    failure: str = ""            # "" when ok, else TRANSPORT|EMPTY|PARSE|SCHEMA|REFUSED
    error: str = ""
    attempts: int = 0
    replies: list = field(default_factory=list)
    #: REFUSED only — the caller decides on the code, never on the error text:
    #: the ``local_only_reason`` (gpu_busy, gateway_down, …) for a local-only
    #: refusal, else the refusal flag itself (budget_refused, isolation_refused,
    #: cannot_honour)
    refused: str = ""

    @property
    def infra(self) -> bool:
        """True when the stage could not produce a judgement at all."""
        return not self.ok


def _is_type(value: Any, kind: str) -> bool:
    if kind in ("integer", "number") and isinstance(value, bool):
        return False                      # JSON booleans are not numbers
    return {
        "object": lambda v: isinstance(v, dict),
        "array": lambda v: isinstance(v, list),
        "string": lambda v: isinstance(v, str),
        "boolean": lambda v: isinstance(v, bool),
        "integer": lambda v: isinstance(v, int),
        "number": lambda v: isinstance(v, (int, float)),
        "null": lambda v: v is None,
    }.get(kind, lambda v: True)(value)


def validate(value: Any, schema: dict, path: str = "$") -> Optional[str]:
    """Return None when ``value`` satisfies ``schema``, else the first error.

    Covers the subset the orchestrator's schemas use: type, required,
    properties, items, enum, minItems. Deliberately small (DP09) — okuro does
    not declare a jsonschema dependency.
    """
    if not isinstance(schema, dict):
        return None
    expected = schema.get("type")
    if expected:
        kinds = expected if isinstance(expected, list) else [expected]
        if not any(_is_type(value, k) for k in kinds):
            return f"{path}: expected {expected}, got {type(value).__name__}"
    if "enum" in schema and value not in schema["enum"]:
        return f"{path}: {value!r} not in {schema['enum']}"
    if isinstance(value, dict):
        for key in schema.get("required", []) or []:
            if key not in value:
                return f"{path}: missing required key {key!r}"
        for key, sub in (schema.get("properties") or {}).items():
            if key in value:
                err = validate(value[key], sub, f"{path}.{key}")
                if err:
                    return err
    if isinstance(value, list):
        if len(value) < int(schema.get("minItems", 0) or 0):
            return f"{path}: fewer than {schema['minItems']} items"
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for i, item in enumerate(value):
                err = validate(item, item_schema, f"{path}[{i}]")
                if err:
                    return err
    return None


_FENCE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL)


def _balanced(raw: str, open_ch: str, close_ch: str) -> Optional[str]:
    start = raw.find(open_ch)
    if start < 0:
        return None
    depth, in_str, esc = 0, False, False
    for i in range(start, len(raw)):
        ch = raw[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return raw[start:i + 1]
    return None


def extract_json(raw: str) -> tuple[bool, Any]:
    """Read one JSON value from a model reply: whole text, a fenced block, or
    the first balanced object/array. Returns ``(found, value)``."""
    text = (raw or "").strip()
    candidates = [text]
    candidates += [m.group(1) for m in _FENCE.finditer(text)]
    for pair in (("{", "}"), ("[", "]")):
        sliced = _balanced(text, *pair)
        if sliced:
            candidates.append(sliced)
    for cand in candidates:
        try:
            return True, json.loads(cand)
        except (json.JSONDecodeError, TypeError, ValueError):
            continue
    return False, None


def _bridge_invoke():
    # Resolved at call time through sys.modules so a test that stubs
    # ``okuro.bridge.invoke.invoke`` reaches every structured stage too.
    import okuro.bridge.invoke  # noqa: F401
    return sys.modules["okuro.bridge.invoke"].invoke


def invoke_structured(
    prompt: str,
    schema: dict,
    *,
    allowed_tools: Optional[list] = None,
    reasks: int = 1,
    transport_retries: int = 1,
    **invoke_kwargs: Any,
) -> StructuredResult:
    """Call an LLM for a schema-valid JSON value.

    ``allowed_tools`` defaults to ``[]`` — no built-in tools. Pass a list to
    grant specific ones (e.g. ``["Read"]``). Remaining keyword arguments go to
    :func:`okuro.bridge.invoke.invoke` unchanged (provider, model, timeout,
    activity_sink, subtask_id, role, system_prompt, ...).

    Budget: ``transport_retries`` extra attempts for a failed call, ``reasks``
    extra attempts for an unusable reply. They are separate on purpose: a
    network blip and a malformed answer are different faults.
    """
    invoke = _bridge_invoke()
    tools = [] if allowed_tools is None else list(allowed_tools)
    result = StructuredResult(ok=False)
    current = prompt
    transport_left, reask_left = transport_retries, reasks
    while True:
        result.attempts += 1
        res = invoke(prompt=current, json_schema=schema, allowed_tools=tools,
                     **invoke_kwargs) or {}
        if not res.get("success"):
            result.error = str(res.get("error") or "call failed")
            flag = refusal(res)
            if flag:
                # refused, not failed: the same call gets the same answer, so it is never
                # retried — the caller decides when to ask again
                code = res.get("local_only_reason") if flag == "local_only_refused" else flag
                result.failure, result.refused = REFUSED, str(code or flag)
                return result
            result.failure = TRANSPORT
            if transport_left > 0:
                transport_left -= 1
                continue
            return result

        raw = res.get("output") or ""
        result.raw = raw
        result.replies.append(raw[:2000])
        if res.get("structured") is not None:
            found, value = True, res["structured"]
        elif not raw.strip():
            found, value = False, None
            result.failure, result.error = EMPTY, "the reply was empty"
        else:
            found, value = extract_json(raw)
            if not found:
                result.failure, result.error = PARSE, "no JSON value in the reply"
        if found:
            err = validate(value, schema)
            if err is None:
                result.ok, result.data, result.failure, result.error = True, value, "", ""
                return result
            result.failure, result.error = SCHEMA, err

        if reask_left <= 0:
            return result
        reask_left -= 1
        current = prompt + _REASK.format(why=result.error)
