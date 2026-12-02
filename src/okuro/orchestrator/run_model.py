# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: B6 — the model a part ACTUALLY ran with, recorded from the provider
#   adapter's own start event, plus the owner-level names for a role and a
#   model. Never derived from today's config: history must not rewrite itself.
# index: model_from_status | record_run_model | model_display | role_name |
#   JOB_KIND_WORDS | job_kind_word
# AGENT_HEADER_END -->
"""The real model per run (orchestrator fix plan B6, owner decision R-V=A).

**What was wrong (MEASURED 2026-10-07, memory 238318b7).** The snapshot showed
a tier ALIAS ("sonnet" / "opus") resolved at READ time from today's
``tier_map``; ``model_used`` is that alias as resolved at dispatch, empty on
half of all parts; the concrete model id the CLI reported was dropped.

**Where the truth is.** Every streaming adapter emits one unified
``status: running`` event whose ``detail.model`` is the model the session runs:

| provider | ``detail.model`` comes from |
|---|---|
| claude | the CLI's own ``system/init`` event (``bridge/streaming/claude.py``) |
| antigravity, local | the model the adapter spawned with |
| codex | the adapter's ``-m`` value — sometimes a ``model_reasoning_effort=…`` |
|       | DIRECTIVE, not a model; such a value is recorded as not reported |

:func:`record_run_model` stores it on the subtask as ``model_ran`` the moment
the session starts, so a running part already names its model.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Optional

logger = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def model_from_status(evt: dict, provider: str = "") -> Optional[dict]:
    """``{"id", "provider", "source", "at"}`` from a unified ``status`` event
    in state ``running``, or None when the event names no model.

    ``id`` is "" when the adapter reported something that is not a model
    name (codex effort directives); ``reported`` keeps the raw value for the
    operator level.
    """
    if not isinstance(evt, dict) or evt.get("type") != "status":
        return None
    if evt.get("state") != "running":
        return None
    detail = evt.get("detail") if isinstance(evt.get("detail"), dict) else {}
    raw = detail.get("model")
    if not isinstance(raw, str) or not raw.strip():
        return None
    raw = raw.strip()
    prov = str(detail.get("provider") or provider or "")
    is_model = "=" not in raw and " " not in raw
    return {
        "id": raw if is_model else "",
        "reported": raw,
        "provider": prov,
        "source": "session_start" if is_model else "not_a_model",
        "at": _now(),
    }


def record_run_model(task_id: str, subtask_id: str, rec: dict, tasks_dir) -> bool:
    """Persist ``rec`` as the subtask's ``model_ran``. Display data: a failed
    write is logged and never fails the dispatch."""
    if not rec or tasks_dir is None:
        return False
    try:
        from pathlib import Path

        from okuro.orchestrator.state import update_subtask

        update_subtask(task_id, subtask_id, {"model_ran": dict(rec)}, Path(tasks_dir))
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("[%s/%s] model_ran not recorded: %r", task_id, subtask_id, exc)
        return False


# ── owner-level names ────────────────────────────────────────────────────

_FAMILY = {"opus": "Opus", "sonnet": "Sonnet", "haiku": "Haiku", "fable": "Fable"}
_DATE_SUFFIX = re.compile(r"-\d{8}$")
_CONTEXT_SUFFIX = re.compile(r"\[[^\]]*\]$")


def model_display(model_id: str) -> str:
    """"claude-opus-5-5" → "Opus 5.5"; "claude-sonnet-4-5-20250929" →
    "Sonnet 4.5"; "gemini-3-pro" → "Gemini 3 Pro"; "" → "".

    The provider prefix is dropped (CLI names are banned at owner level,
    decision 3dc38379); the date suffix and a context-window tag go to the
    operator level with the raw id.
    """
    mid = _CONTEXT_SUFFIX.sub("", str(model_id or "").strip())
    if not mid:
        return ""
    mid = _DATE_SUFFIX.sub("", mid)
    if mid.lower().startswith("claude-"):
        rest = mid[len("claude-"):].split("-")
        family = next((p for p in rest if p.lower() in _FAMILY), "")
        nums = [p for p in rest if p.isdigit()]
        if family:
            name = _FAMILY[family.lower()]
            return f"{name} {'.'.join(nums)}".strip()
    if mid.lower() in _FAMILY:
        return _FAMILY[mid.lower()]
    words = []
    for tok in re.split(r"[-_\s]+", mid):
        if not tok:
            continue
        if tok.lower() == "gpt":
            words.append("GPT")
        elif tok[0].isalpha() and tok.isalpha():
            words.append(tok[0].upper() + tok[1:])
        else:
            words.append(tok)
    return " ".join(words)


#: Tokens a role id spells in lower case that a person reads as an acronym.
_ROLE_ACRONYMS = {
    "ai": "AI", "api": "API", "ui": "UI", "ux": "UX", "llm": "LLM", "mcp": "MCP",
    "comfyui": "ComfyUI", "seo": "SEO", "qa": "QA", "cto": "CTO", "ceo": "CEO",
    "cfo": "CFO", "coo": "COO", "cmo": "CMO", "cpo": "CPO", "devops": "DevOps",
    "gpu": "GPU", "ml": "ML", "3d": "3D", "okuro": "okuro",
}


def role_name(role_id: str) -> str:
    """"research-engineer" → "Research engineer"; "comfyui-workflow-designer"
    → "ComfyUI workflow designer". The role id stays at operator level."""
    rid = str(role_id or "").strip()
    if not rid:
        return ""
    toks = [t for t in re.split(r"[-_\s]+", rid) if t]
    out = []
    for i, t in enumerate(toks):
        low = t.lower()
        if low in _ROLE_ACRONYMS:
            out.append(_ROLE_ACRONYMS[low])
        else:
            out.append(low.capitalize() if i == 0 else low)
    return " ".join(out)


#: What a person calls each job kind (okuro.jobs.kinds.KINDS + planner aliases).
JOB_KIND_WORDS = {
    "pull": "download",
    "model_pull": "download",
    "test_batch": "test run",
    "research": "research",
    "shell": "script",
    "gpu": "GPU work",
}


def job_kind_word(kind: str) -> str:
    return JOB_KIND_WORDS.get(str(kind or ""), "job")
