# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Orchestrator intake gate — assess task clarity before decomposition.
# index:
#   imports
#   def assess_task_clarity
#   def _build_assessment_prompt
#   CLARITY_SCHEMA / _normalize_assessment
#   def _fallback_question
#   CLARITY_LEVELS / MISSING_PIECES / def _decide_assessment   (bridge decide mode)
# AGENT_HEADER_END -->
"""Orchestrator intake gate — assess task clarity before decomposition.

When `okuro orchestrator "..."` is invoked with a vague description, the
decomposer wastes a strategic-tier LLM call producing a low-quality plan
and the user wastes turns iterating. This module short-circuits that:
ask a fast/cheap LLM whether the description is concrete enough; if not,
return targeted questions to the caller (HTTP API → frontend / MCP).

Parallel to `okuro.sense.bootstrap.intake` — that one runs at agent-session
startup (Claude Code, Codex). This one runs at orchestrator task creation.
Both follow the same P0 question taxonomy (target file/module, success
criteria, scope, constraints).

Cache by `hash(description)` so retries / preview round-trips don't re-pay
the bridge_invoke cost.
"""

from __future__ import annotations

import hashlib
import logging
from typing import Optional

logger = logging.getLogger("okuro.orchestrator.clarity")


# Ask-by-default policy. Confidence < 0.9 → intake gate (return clarifying
# questions); only a near-perfect spec (>= 0.9) skips straight to auto-execute.
# Raised from 0.6 so nearly every real task gets clarified before planning.
CONFIDENCE_THRESHOLD = 0.9
# Smart-gate deliberation band RETIRED. The band was [CONFIDENCE_THRESHOLD,
# DELIBERATE_CONFIDENCE_CEILING) — clear-enough-to-plan-but-fuzzy tasks routed
# to multiperspective deliberation before planning. In practice real clarity
# scores are bimodal (<=0.58 or >=0.75), so the band never fired. Setting
# ceiling == threshold (0.9) makes the band empty: confidence < 0.9 → intake
# (ask questions), >= 0.9 → auto-execute. No deliberate-by-band routing.
DELIBERATE_CONFIDENCE_CEILING = 0.9
# Up to 10 clarifying questions per intake (was 5) — pairs with the aggressive
# ask-by-default threshold so a fuzzy task can be fully pinned down in one pass.
MAX_QUESTIONS = 10
# bridge_invoke timeout. MUST cover a COLD CLI-subprocess spawn (claude/codex/
# gemini `-p` fast-draft), which routinely exceeds 10s. At 10s the call timed
# out on EVERY invocation → assess_task_clarity fail-opened to confidence=1.0,
# silently disabling the intake gate AND the smart-gate deliberation band
# (both became unreachable in practice). 45s lets the cold spawn complete so
# the gate returns a real confidence; fail-open remains only for a genuine
# bridge outage, which is now rare rather than universal.
ASSESSMENT_TIMEOUT_SECONDS = 45


_ASSESSMENT_PROMPT = """You are a task-intake auditor for an autonomous code orchestrator.

A user submitted this task description for autonomous execution. Your job: decide
if the description is CONCRETE enough for an LLM planner to produce a useful plan,
or if critical context is missing.

Task description:
\"\"\"{description}\"\"\"
{project_context_block}
Score CONFIDENCE 0.0-1.0:
- 1.0 = target files/modules named, success criteria explicit, scope bounded
- 0.6 = enough to plan but some details fuzzy
- 0.3 = ambiguous goal, no specific files, unclear scope
- 0.0 = single vague verb, no nouns, no scope

If confidence < {threshold}, list up to 5 SPECIFIC missing pieces. Pick from:
- target file/module (which file or directory?)
- success criteria (what does "done" look like?)
- scope (one file, one module, the whole project?)
- tool/CLI constraint (any required tool or framework?)
- deadline or priority
- inputs/outputs expected

Output ONLY a JSON object on a single line, no prose:
{{"confidence": 0.X, "missing": ["...", "..."]}}
"""


def _build_assessment_prompt(description: str, project_context: Optional[dict]) -> str:
    """Render the assessment prompt with optional project context."""
    if project_context:
        bits = []
        if project_context.get("project"):
            bits.append(f"Project slug: {project_context['project']}")
        if project_context.get("recent_progress"):
            bits.append(f"Recent progress: {project_context['recent_progress'][:200]}")
        if project_context.get("path"):
            bits.append(f"Project root: {project_context['path']}")
        ctx_block = "\nProject context:\n" + "\n".join(bits) + "\n" if bits else ""
    else:
        ctx_block = ""
    return _ASSESSMENT_PROMPT.format(
        description=description.strip(),
        project_context_block=ctx_block,
        # R11 — the SAME threshold the gate blocks on. The prompt used to ask
        # for missing pieces only below 0.6 while the gate blocked below 0.9,
        # so a 0.75 score blocked creation with nothing to answer.
        threshold=CONFIDENCE_THRESHOLD,
    )


CLARITY_SCHEMA: dict = {
    "type": "object",
    "required": ["confidence", "missing"],
    "properties": {
        "confidence": {"type": "number"},
        "missing": {"type": "array", "items": {"type": "string"}},
    },
}

# A blocked brief always carries at least this to answer (R11).
_FALLBACK_MISSING = ["success criteria"]


def _normalize_assessment(payload: dict) -> dict:
    confidence = max(0.0, min(1.0, float(payload.get("confidence", 0.0))))
    missing = [str(m).strip() for m in (payload.get("missing") or []) if str(m).strip()]
    return {"confidence": confidence, "missing": missing[:MAX_QUESTIONS]}


def _missing_to_questions(missing: list[str]) -> list[str]:
    """Turn missing-piece labels into actionable user-facing questions.

    The model returns terse labels ("target file/module"); we expand to the
    same P0 phrasing used in src/okuro/sense/bootstrap/intake.py so the user
    sees one consistent intake voice across surfaces.
    """
    mapping = {
        "target file/module": "Which file or module should this touch?",
        "success criteria": "What does 'done' look like for this task?",
        "scope": "Is the scope one file, one module, or the whole project?",
        "tool/cli constraint": "Any required tool, CLI, or framework constraint?",
        "deadline or priority": "Is there a deadline or priority level?",
        "inputs/outputs expected": "What inputs and outputs do you expect?",
    }
    out: list[str] = []
    for m in missing:
        key = m.lower().strip().rstrip(".?!")
        # Try direct match first, then prefix match
        if key in mapping:
            out.append(mapping[key])
        else:
            matched = next(
                (v for k, v in mapping.items() if key.startswith(k) or k in key),
                None,
            )
            out.append(matched or _fallback_question(m))
    # Dedup preserving order
    seen: set[str] = set()
    deduped: list[str] = []
    for q in out:
        if q not in seen:
            seen.add(q)
            deduped.append(q)
    return deduped[:MAX_QUESTIONS]


def _fallback_question(label: str) -> str:
    """When the model returns a missing-piece label we don't know, keep it
    as a clarifying prompt rather than dropping it on the floor."""
    label = label.strip().rstrip(".?!")
    if not label:
        return "Can you provide more detail?"
    return f"Can you clarify: {label}?"


def _hash_key(description: str, project_slug: Optional[str]) -> str:
    """Stable cache key — same description + project = same answer."""
    raw = f"{(project_slug or '').strip()}::{description.strip()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# Parsed assessments by description+project hash. Only a JUDGEMENT is cached:
# the old lru_cache stored the raw reply before parsing, so one malformed reply
# failed the gate open for that description for the life of the API process.
_CACHE: "dict[str, dict]" = {}
_CACHE_MAX = 256


# The rubric of _ASSESSMENT_PROMPT as one ordered SCORE question; confidence
# is the expected value of the level probabilities.
CLARITY_LEVELS: dict = {
    "vague": "a single vague verb, no nouns, no scope",
    "ambiguous": "ambiguous goal, no specific files, unclear scope",
    "plannable": "enough to plan, but some details are fuzzy",
    "concrete": "target files or modules named, success criteria explicit, scope bounded",
}
_LEVEL_VALUES = (0.0, 0.3, 0.6, 1.0)
# One yes/no per P0 piece: is it missing in a way a planner would need?
# Labels are the keys _missing_to_questions maps to user-facing questions.
MISSING_PIECES = ("target file/module", "success criteria", "scope", "tool/cli constraint",
                  "deadline or priority", "inputs/outputs expected")


def _decide_questions() -> dict:
    qs = {"clarity": {"type": "score",
                      "instructions": ("How concrete is this task description for an "
                                       "autonomous planner?"),
                      "criteria": CLARITY_LEVELS}}
    for i, piece in enumerate(MISSING_PIECES):
        qs[f"missing_{i}"] = {
            "type": "noul",
            "instructions": (f"A planner would need the user to specify the {piece}, and "
                             "the description does not state it."),
        }
    return qs


def _decide_assessment(prompt_state: str, capability: str, timeout: int) -> Optional[dict]:
    """The assessment through the bridge's decide mode, or None (no judgement)."""
    from okuro.bridge.decide import decide

    res = decide(prompt_state, _decide_questions(), capability=capability, timeout=timeout)
    if not res.get("ok"):
        logger.warning("[clarity] no judgement via %s: %s",
                       res.get("provider") or "decide", res.get("error"))
        return None
    answers = res.get("answers") or {}
    probs = (answers.get("clarity") or {}).get("probabilities") or {}
    confidence = sum(float(probs.get(str(i), 0.0)) * v for i, v in enumerate(_LEVEL_VALUES))
    ranked = sorted(((float((answers.get(f"missing_{i}") or {}).get("noul", 0.0)), piece)
                     for i, piece in enumerate(MISSING_PIECES)), reverse=True)
    return _normalize_assessment({"confidence": round(confidence, 4),
                                  "missing": [piece for p, piece in ranked if p >= 0.5]})


# Cloud fallback tier: STANDARD. The intake gate runs once per user-submitted
# orchestrator task (low volume) and its verdict decides whether the user is
# interrupted with questions or a whole decomposition is spent on a vague
# brief — the owner already lifted it off the fast tier once for quality
# (memory 7ea61e0a). Per-call tier choice: the owner, 2026-10-01.
from okuro.bridge.decide import FALLBACK_CAPABILITY as _CLARITY_CAPABILITY  # noqa: E402


def assess_task_clarity(
    description: str,
    project_context: Optional[dict] = None,
    capability: str = _CLARITY_CAPABILITY,
) -> dict:
    """Assess whether a task description is concrete enough to decompose.

    Args:
        description: User-supplied task description.
        project_context: Optional dict {project, recent_progress, path}.
        capability: Cloud-fallback capability for the bridge's decide mode —
            default the standard tier (see _CLARITY_CAPABILITY).

    Returns:
        {confidence: float 0.0-1.0, missing: list[str], questions: list[str]}

        - confidence ≥ 0.6 → caller should proceed with decomposition.
        - confidence < 0.6 → caller should surface `questions` to the user
          and skip decomposition (unless force/skip_intake override is set).

    On bridge failure, defaults to confidence=1.0 (FAIL OPEN — don't block
    the user because of an LLM availability hiccup; the decomposer will
    handle vague input as best it can, same as today).
    """
    description = (description or "").strip()
    if not description:
        # Empty description — caller should reject before this, but be safe
        return {
            "confidence": 0.0,
            "missing": ["task description is empty"],
            "questions": ["What would you like to do?"],
        }

    project_slug = (project_context or {}).get("project") if project_context else None
    cache_key = _hash_key(description, project_slug)
    prompt = _build_assessment_prompt(description, project_context)

    cached = _CACHE.get(cache_key)
    if cached is None:
        logger.info("[clarity] assessing description (cache_key=%s, cap=%s)",
                    cache_key[:8], capability)
        # The decision model reads the task (and project context) as its
        # state; the rubric and the missing pieces are typed questions.
        state = prompt[prompt.index("Task description:"):prompt.index("Score CONFIDENCE")].strip()
        try:
            cached = _decide_assessment(state, capability, ASSESSMENT_TIMEOUT_SECONDS)
        except Exception as exc:  # noqa: BLE001 — the gate fails open, never raises
            logger.warning("[clarity] decide failed: %s", exc)
            cached = None
        if cached is None:
            # No judgement (outage, or nothing answered). Policy: never block
            # the user on an LLM failure — fail open, and do NOT cache it, so
            # the next submission asks again.
            logger.warning("[clarity] FAIL OPEN")
            return {"confidence": 1.0, "missing": [], "questions": []}
        if len(_CACHE) >= _CACHE_MAX:
            _CACHE.pop(next(iter(_CACHE)))
        _CACHE[cache_key] = cached

    missing = list(cached["missing"])
    if cached["confidence"] < CONFIDENCE_THRESHOLD and not missing:
        # R11 — the gate blocks below the threshold, so a blocked brief must
        # carry something to answer.
        missing = list(_FALLBACK_MISSING)
    questions = _missing_to_questions(missing) if missing else []
    return {
        "confidence": cached["confidence"],
        "missing": missing,
        "questions": questions,
    }


def clear_cache() -> None:
    """Test-only: reset the assessment cache between cases."""
    _CACHE.clear()
