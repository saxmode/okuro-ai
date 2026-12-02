# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The RUNNER CONTRACT's declaration half (Recipe levers plan 74c10a6a
#          §2a): every entry of media/make.py RUNNERS and every Recipe runner
#          kind names WHERE its ParamSpec rows come from. Python/llama runners
#          carry a declared PARAMS schema here (kept OUT of make.py so the
#          parallel W1-runs work on the runner bodies merges cleanly); ComfyUI
#          runners harvest their graph through /object_info.
# index: PARAMS (speak / write / see / listen) · CALL_TARGETS (drift check)
#        MODULE_SOURCES (RUNNERS entry -> source) · RUNNER_KIND_SOURCES
#        source_for(module, runner) · declared_rows(module)
# AGENT_HEADER_END -->
"""Declared parameter schemas + the source map of the runner contract.

Sources (one per runner, never two):

* ``object_info`` — a stored comfy-graph Recipe graph (Draw/Film/Compose/
  Shape/Depth …). okuro builds no graph in code (Onboarding v2 P5): a
  ``comfy-builder`` Recipe has no source.
* ``runner_schema`` — Python / llama runners: the rows below. Each row's
  ``path`` says which seam it is set at (``runner:<kwarg>`` = a keyword of the
  call the runner makes; ``body:<field>`` = a field of the OpenAI-compatible
  request body). The contract test checks every ``runner:`` kwarg against the
  real call signature (CALL_TARGETS) and its default against the signature's.
"""

from __future__ import annotations

from typing import Optional

from okuro.ai_models.levers.params import ParamSpec

#: Every declared row's ``source`` = ``runner_schema@<module>``.
def _src(module: str) -> str:
    return f"runner_schema@{module}"


#: Declared schemas. Bounds carry evidence (CODE-READ, file:line) in the
#: description where the bound is not the parameter's own type.
PARAMS: dict[str, list[ParamSpec]] = {
    # peer/delivery/tts.py:508 synth(text, voice=None, *, speed=1.0, lang="en-us", …)
    "speak": [
        ParamSpec(name="speed", type="float", path="runner:speed", source=_src("speak"),
                  min=0.5, max=2.0, step=0.05, default=1.0,
                  description="Speaking pace (1.0 = the voice's own). Kokoro refuses "
                              "outside 0.5-2.0 (kokoro_onnx/__init__.py:182)."),
        ParamSpec(name="voice", type="text", path="runner:voice", source=_src("speak"),
                  default=None,
                  description="Engine-native voice id; Kokoro also takes a blend "
                              "'a:70,b:30' (tts.py synth docstring). None = the role's voice."),
        ParamSpec(name="lang", type="text", path="runner:lang", source=_src("speak"),
                  default="en-us",
                  description="Phonemizer language code (espeak, e.g. en-us, en-gb, de)."),
    ],
    # inference/text_serve.py:193 generate_text(bundle_id, prompt, *,
    #   system_prompt=None, temperature=0.7, timeout=120, on_status=None)
    # top_p / max_tokens are NOT on this seam today (plan §1c) — W1-runs widens
    # it; a row added here without the seam fails the contract test.
    "write": [
        ParamSpec(name="temperature", type="float", path="runner:temperature",
                  source=_src("write"), min=0.0, max=2.0, step=0.05, default=0.7,
                  description="Sampling temperature: lower = focused, higher = varied "
                              "(OpenAI-compatible range 0-2)."),
        ParamSpec(name="system_prompt", type="text", path="runner:system_prompt",
                  source=_src("write"), default=None,
                  description="Instructions sent as the system message."),
    ],
    # media/make.py _run_see: POST {gateway}/v1/chat/completions, body
    # {"model", "max_tokens": 1024, "stream", "messages"} (OpenAI-compatible;
    # the local gateway publishes no /openapi.json — MEASURED 404 on 13337).
    "see": [
        ParamSpec(name="max_tokens", type="int", path="body:max_tokens", source=_src("see"),
                  min=1, max=8192, step=1, default=None,
                  description="Longest answer in tokens (the runner sends 1024 today)."),
        ParamSpec(name="temperature", type="float", path="body:temperature",
                  source=_src("see"), min=0.0, max=2.0, step=0.05, default=None,
                  description="Sampling temperature (None = the server's default)."),
        ParamSpec(name="top_p", type="float", path="body:top_p", source=_src("see"),
                  min=0.0, max=1.0, step=0.01, default=None,
                  description="Nucleus sampling cut-off (None = the server's default)."),
    ],
    # faster_whisper WhisperModel.transcribe(audio, language=None, task='transcribe',
    #   …, beam_size=5, …, vad_filter=False, …) — make.py _run_listen calls it
    "listen": [
        ParamSpec(name="beam_size", type="int", path="runner:beam_size", source=_src("listen"),
                  min=1, max=10, step=1, default=5,
                  description="Beam search width: 1 = greedy (fast), more = fewer wrong words."),
        ParamSpec(name="vad_filter", type="bool", path="runner:vad_filter",
                  source=_src("listen"), default=False,
                  description="Skip silence before recognising (the runner sends True today)."),
        ParamSpec(name="language", type="text", path="runner:language", source=_src("listen"),
                  default=None,
                  description="Spoken language code (e.g. en, de); None = detect it."),
    ],
}

#: module -> "module:callable" whose signature the ``runner:`` rows must match
#: (contract test: kwarg exists; declared default == signature default).
#: ``body:`` rows are checked against OPENAI_CHAT_BODY instead.
CALL_TARGETS = {
    "speak": "okuro.peer.delivery.tts:synth",
    "write": "okuro.inference.text_serve:generate_text",
    "listen": "faster_whisper:WhisperModel.transcribe",
}
#: Fields of an OpenAI-compatible /v1/chat/completions body a ``body:`` row may name.
OPENAI_CHAT_BODY = frozenset({"max_tokens", "temperature", "top_p", "top_k", "seed",
                              "presence_penalty", "frequency_penalty", "stop",
                              "repeat_penalty", "min_p"})

#: Every media/make.py RUNNERS entry -> its ParamSpec source.
MODULE_SOURCES = {
    "draw": "recipe_graph",        # its comfy-graph Recipe -> object_info
    "film": "recipe_graph",
    "compose": "recipe_graph",
    "shape": "recipe_graph",
    "speak": "runner_schema",
    "write": "runner_schema",
    "see": "runner_schema",
    "listen": "runner_schema",
}
#: Every Recipe runner kind (ai_models/recipes.RUNNERS) -> its ParamSpec source.
#: ``python`` / ``llama`` resolve per Module through PARAMS (a Module without
#: PARAMS has no source — the test fails). A removed runner
#: (recipes.REMOVED_RUNNERS, Onboarding v2 P5) has none.
RUNNER_KIND_SOURCES = {
    "comfy-graph": "object_info",
    "python": "runner_schema",
    "llama": "runner_schema",
    # Onboarding v2 P2: the {{setting.<name>}} placeholders of its requests
    "runtime-http": "request_template",
}
def source_for(module: str, runner: Optional[str]) -> Optional[str]:
    """The ParamSpec source of one (Module, Recipe runner): ``object_info`` ·
    ``runner_schema`` · ``request_template`` — None = no source (a removed
    ``comfy-builder`` runner, or the runner contract is broken for it)."""
    kind = str(runner or "").split(":", 1)[0]
    if kind == "comfy-graph":
        return "object_info"
    if kind in ("python", "llama"):
        return "runner_schema" if module in PARAMS else None
    if kind == "runtime-http":
        return "request_template"
    return None


def declared_rows(module: str) -> list[dict]:
    return [p.to_dict() for p in PARAMS.get(module, [])]


__all__ = ["PARAMS", "CALL_TARGETS", "OPENAI_CHAT_BODY", "MODULE_SOURCES",
           "RUNNER_KIND_SOURCES", "source_for", "declared_rows"]
