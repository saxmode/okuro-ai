# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The clean-room beat sheet — the method's steps up to the beat sheet as ONE
#   call with every input inline and nothing else: no tools, no MCP, no CLAUDE.md, no
#   okuro memory. What a measured experiment runs, because an agent in okuro's loop
#   follows okuro's protocol (read memory first) over any run-level rule.
# index: TRANSLATION_MATRIX | SCHEMA | SYSTEM | prompt_for | beats
# AGENT_HEADER_END -->
"""Clean-room beat sheets for measured experiments.

Found on the two-reader proof (2026-11-08): authors spawned by the orchestrator read okuro
memory before anything else — the protocol every okuro agent carries says so, and it
outranks an instruction inside the method. One of them opened the note that describes the
experiment. An instruction cannot make such an author blind; construction can.

So a measured beat sheet is ONE structured call through okuro's bridge in tool mode (no MCP
servers, no CLAUDE.md or user memory, no dynamic context, no tools): the same model tier as
the agent path, the same method text up to the beat sheet, and every file the method names
inlined — the facts, the source, the purpose, the reader, the reader's operations and topics
from okuro-people, and the translation research. The reply carries the files the agent would
have written; they land where the agent would have written them, so every measure reads both
paths alike. The exact prompt is hashed and kept, so a run can be reproduced and audited.
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any, Callable, Optional

TRANSLATION_MATRIX = "ac79d583-fb8f-428f-bcab-ba5afc9fdb38"

SCHEMA = {
    "type": "object",
    "required": ["ledger", "show_js", "meta", "report"],
    "properties": {
        "ledger": {"type": "string", "description": "the full text of <reader>/ledger.txt"},
        "show_js": {"type": "string", "description": "the full text of <reader>/show.js"},
        "meta": {"type": "object", "required": ["title", "lang"],
                 "properties": {"title": {"type": "string"}, "lang": {"type": "string"}}},
        "report": {"type": "string", "description": "the final message the method asks for"},
    },
}

SYSTEM = ("You are a presentation author. You work only from the material in the message: it is complete. "
          "Reply with the JSON object the schema asks for, nothing else.")

CLEAN_ROOM = """CLEAN-ROOM RUN. You have no tools and no files: every file the method below names is given in full after it,
under its own heading. Where the method says to call prism_stage_reader, its answer is the READER VIEW given below.
Where it says to read the translation research, it is given below. Where it says to write a file, put that file's
full text into the matching field of your JSON reply: ledger.txt → "ledger", show.js → "show_js", meta.json →
"meta". Your final message goes into "report". Take every decision the method asks for yourself; nobody is asked.
"""


def _matrix() -> str:
    from okuro.sense.artifacts import artifact_get
    a = artifact_get(TRANSLATION_MATRIX) or {}
    return f"{a.get('title', '')}\n\n{a.get('body', '')}"


def prompt_for(run, reader: str, *, matrix: Optional[str] = None) -> str:
    """The whole clean-room prompt for one reader of a beats-scope run."""
    from okuro.prism.stage.readers import reader_topics
    from okuro.prism.stage.runs import method_for

    rdir = run.reader_dir(reader)
    m = json.loads((run.dir / "run.json").read_text())
    person = m.get("recipients", {}).get(reader, {}).get("person_id", "")
    view = json.loads((rdir / "reader.json").read_text()) if (rdir / "reader.json").exists() else {}
    source = (run.dir / "source.txt").read_text()
    if person:
        view["topics"] = reader_topics(person, source)
    parts = [CLEAN_ROOM, "=== THE METHOD ===", method_for(run)]
    for name in ("purpose.txt", "facts.txt", "source.txt"):
        f = run.dir / name
        if f.exists():
            parts += [f"=== {name} ===", f.read_text()]
    parts += [f"=== {reader}/recipient.txt ===", (rdir / "recipient.txt").read_text(),
              f"=== READER VIEW ({reader}, what prism_stage_reader returns) ===",
              json.dumps(view, indent=1, ensure_ascii=False),
              "=== THE TRANSLATION RESEARCH ===", matrix if matrix is not None else _matrix()]
    return "\n\n".join(parts)


def beats(run, reader: str, *, model: str = "opus", thinking_tokens: int = 24000,
          invoke: Optional[Callable[..., Any]] = None) -> dict[str, Any]:
    """Write the reader's ledger.txt, show.js and meta.json from one clean-room call; return a receipt."""
    if run.scope != "beats":
        raise ValueError("a clean-room beat sheet belongs to a run opened with scope='beats'")
    rdir = run.reader_dir(reader)
    prompt = prompt_for(run, reader)
    if invoke is None:
        from okuro.bridge.structured import invoke_structured as invoke
    started = time.time()
    res = invoke(prompt, SCHEMA, provider="claude", model=model, tool=True, system_prompt=SYSTEM,
                 thinking_tokens=thinking_tokens, timeout=3600)
    value, ok = getattr(res, "data", None), getattr(res, "ok", False)
    receipt = {"reader": reader, "model": model, "thinking_tokens": thinking_tokens, "ok": bool(ok and value),
               "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(), "prompt_chars": len(prompt),
               "seconds": round(time.time() - started, 1),
               "error": None if ok and value else (getattr(res, "error", "") or "no value")}
    (rdir / "cleanroom-prompt.txt").write_text(prompt)
    if receipt["ok"]:
        (rdir / "ledger.txt").write_text(value["ledger"].rstrip() + "\n")
        (rdir / "show.js").write_text(value["show_js"].rstrip() + "\n")
        (rdir / "meta.json").write_text(json.dumps(value["meta"], ensure_ascii=False))
        receipt["report"] = value.get("report", "")
    (rdir / "cleanroom.json").write_text(json.dumps(receipt, indent=1, ensure_ascii=False))
    return receipt
