# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro·prism strict-mode flag — ONE switch and ONE escape hatch for
#   every hard-fail the overhaul adds (engine-A HTTP seal, engine-A function
#   seal, retired-compiler seal, variety quotas, shape defaults, capacity
#   bounds, recipient-context refusals).
# index: PrismStrictError | strict_enabled | collect_warnings | warn_or_fail |
#   ENGINE_A_BUILD_ENTRIES | seal_engine_a_build | WORKFLOW_PATH |
#   COMPILER_BUILD_ENTRY | COMPILER_DOORS | seal_compiler_build
# AGENT_HEADER_END -->
"""The ``prism.strict`` feature flag and its warn-or-fail helper.

Every hard-fail added by the prism overhaul routes through :func:`warn_or_fail`
so there is exactly one rollback: set ``prism.strict: false`` in
``~/.okuro/config.yaml`` (or ``OKURO_PRISM_STRICT=0``) and every new refusal
degrades to a LOUD structured warning instead of an exception. The warning is
never swallowed — it is logged and, inside :func:`collect_warnings`, collected
so the caller ships it with the deck.

Default is ON: a new deck should refuse rather than silently ship a defect. The
OFF path exists to unblock a build, not to hide one.
"""
from __future__ import annotations

import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any
from okuro.db.engine import okuro_home

logger = logging.getLogger(__name__)

STRICT_DEFAULT = True
_ENV = "OKURO_PRISM_STRICT"
_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}

#: Collected warnings for the innermost active :func:`collect_warnings` scope.
_sink: ContextVar[list[dict[str, Any]] | None] = ContextVar("prism_warnings", default=None)


class PrismStrictError(RuntimeError):
    """A refusal raised because ``prism.strict`` is on.

    Carries the machine-readable ``code`` and the structured ``fields`` so an
    API layer can render it without re-parsing the message.
    """

    def __init__(self, code: str, message: str, **fields: Any):
        self.code = code
        self.fields = fields
        super().__init__(message)


def _config_path() -> Path:
    return okuro_home() / "config.yaml"


def strict_enabled() -> bool:
    """``prism.strict`` — env override wins, then ``~/.okuro/config.yaml``,
    then :data:`STRICT_DEFAULT`. Any read failure falls back to the default
    rather than turning enforcement off by accident."""
    env = os.environ.get(_ENV)
    if env is not None:
        v = env.strip().lower()
        if v in _TRUE:
            return True
        if v in _FALSE:
            return False
    try:
        import yaml

        data = yaml.safe_load(_config_path().read_text()) or {}
        block = data.get("prism")
        if isinstance(block, dict) and "strict" in block:
            return bool(block["strict"])
    except Exception:  # noqa: BLE001 — a missing/broken config must not disable the gate
        pass
    return STRICT_DEFAULT


@contextmanager
def collect_warnings() -> Iterator[list[dict[str, Any]]]:
    """Collect every non-strict :func:`warn_or_fail` raised inside the block.

    The list is yielded live, so a caller can attach it to its result even when
    the body raises. Scopes nest; the innermost one receives the warnings.
    """
    found: list[dict[str, Any]] = []
    token = _sink.set(found)
    try:
        yield found
    finally:
        _sink.reset(token)


def warn_or_fail(code: str, message: str, **fields: Any) -> None:
    """Refuse under ``prism.strict``; otherwise log loudly and record.

    ``code`` is a stable machine identifier (``shape_missing``,
    ``quota_adjacent_repeat``, …) — assert on it in tests, never on the prose.
    """
    if strict_enabled():
        raise PrismStrictError(code, message, **fields)
    logger.warning("prism.strict OFF — %s: %s %s", code, message, fields or "")
    sink = _sink.get()
    if sink is not None:
        sink.append({"code": code, "message": message, **fields})


#: The legacy facet engine's BUILD entry points — the functions that create a
#: NEW engine-A deck. Each calls :func:`seal_engine_a_build` before any work.
#: Its EDIT entries (edit_doc, run_ops_instruction, generate_alternatives,
#: pick_alternative, retailor_facets, apply ops) mutate an existing legacy doc
#: for the /prism gallery and stay open, exactly as their HTTP routes do.
ENGINE_A_BUILD_ENTRIES: frozenset[str] = frozenset({
    "okuro.prism.generate.generate_doc",
    "okuro.prism.assemble.build_deck",
})


def seal_engine_a_build(entry: str) -> None:
    """Refuse a NEW engine-A deck under ``prism.strict``, whoever the caller is.

    The seal used to sit on the doors only — the MCP tool names in
    ``prism.mcp_tools.SEALED_TOOLS`` and the two POST routes in
    ``orchestrator/api/prism.py`` — so an in-process import walked straight
    past it: resonance's prism medium did, and handover's prism target did.
    Sealing the function closes every door at once, including the next one.

    There is deliberately no allowlist of sanctioned callers. Under strict the
    set is empty: the two HTTP routes reach a build entry only with strict off
    (their own seal refuses first, before a job exists), and no engine-A edit
    path calls a build entry. An allowlist here could only ever be a bypass.
    ``prism.strict: false`` degrades this to a collected warning, like every
    other refusal in this module.
    """
    warn_or_fail(
        "engine_a_build",
        f"{entry} builds a NEW deck in the legacy facet engine (/prism), which is "
        f"sealed. {WORKFLOW_PATH} Set prism.strict: false in ~/.okuro/config.yaml "
        "to override.",
        entry=entry,
    )


#: Where every refusal in this module sends the caller: the ONE build path
#: (ruling R4). The compiler used to be named here too, as the artifact entry;
#: it is sealed below.
WORKFLOW_PATH = (
    "Build decks with the prism-deck workflow: okuro.prism.workflow.launch("
    "artifact_id, recipients) starts orchestrator workflow 'prism-deck', or drive "
    "its steps yourself: prism_deck_open -> understand -> recipient -> topics -> "
    "gather -> author -> prism_deck_assemble. Decks land in the deck2 store and "
    "render at /prism/deck."
)

#: Engine B's bottom-up compiler entry — the shape rejected on 07-25, retired by
#: ruling R4 and sealed seal-first (P1.6 = B, 2026-09-22). It calls
#: :func:`seal_compiler_build` with this name before any stage runs.
COMPILER_BUILD_ENTRY = "okuro.prism.compiler.pipeline.PrismCompiler.compile_authored_deck_doc"

#: The product doors that reached :data:`COMPILER_BUILD_ENTRY` when it was
#: retired, each with the label its refusal shows. Every door seals on its first
#: line, so a refusal leaves no job, no source artifact and no deck behind; the
#: entry's own seal catches the next door nobody has listed yet.
#:
#: This is a DOOR MAP, not an allowlist: every door on it refuses. A guard test
#: reads the call sites out of the source and fails on one missing from here.
COMPILER_DOORS: dict[str, str] = {
    "okuro.prism.mcp_tools.handle_tool": "MCP prism_build_from_artifact",
    "okuro.orchestrator.api.prism.compile_deck2": "POST /api/prism/deck2/compile",
    "okuro.orchestrator.api.prism.retailor_deck2":
        "POST /api/prism/deck2/{id}/retailor (the viewer's Re-tailor)",
    "okuro.handover.registry._produce_prism": "handover to prism",
    "okuro.resonance.render._prism_adapter": "resonance's prism medium",
}


def seal_compiler_build(caller: str) -> None:
    """Refuse a deck built through the retired compiler under ``prism.strict``.

    Same shape as :func:`seal_engine_a_build`: a loud stable code
    (``compiler_build``), no allowlist, and ``prism.strict: false`` degrades it
    to a collected warning with today's behaviour behind it. Doors pass their
    dotted name (a :data:`COMPILER_DOORS` key); the entry passes
    :data:`COMPILER_BUILD_ENTRY`.

    The workflow launcher exists behind this seal but no door calls it yet: the
    switch lands after P1.1-P1.3 and one proven end-to-end workflow deck. Until
    then Re-tailor, handover-to-prism and resonance's prism medium build nothing
    under strict — the cost the owner accepted with the ruling.
    """
    label = COMPILER_DOORS.get(caller, caller)
    warn_or_fail(
        "compiler_build",
        f"{label} builds through the retired compiler path "
        "(compile_authored_deck_doc), which is sealed: prism has one build path. "
        f"{WORKFLOW_PATH} Set prism.strict: false in ~/.okuro/config.yaml to "
        "override.",
        caller=caller,
    )


__all__ = [
    "COMPILER_BUILD_ENTRY",
    "COMPILER_DOORS",
    "ENGINE_A_BUILD_ENTRIES",
    "PrismStrictError",
    "STRICT_DEFAULT",
    "WORKFLOW_PATH",
    "collect_warnings",
    "seal_compiler_build",
    "seal_engine_a_build",
    "strict_enabled",
    "warn_or_fail",
]
