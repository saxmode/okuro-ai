# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: MCP surface for prism motion decks — the instruments ONE agent uses while it
#   holds the whole reasoning thread: open a run (and receive the method), build,
#   render-check, have another model family check the facts, record rulings, write the
#   results page, and launch the whole job as an orchestrator workflow.
# index: get_tools | handle_tool | _dispatch
# AGENT_HEADER_END -->
"""MCP tools for prism motion decks (okuro.stage underneath).

    prism_stage_open       -> what + to whom (or a source): the run folder, its readers and THE METHOD
    prism_stage_reader     -> the reader's operations and per-topic knowledge, from okuro-people
    prism_stage_cleanroom  -> a measured run's beat sheet from one call with every input inline, nothing else
    prism_stage_build      -> one reader's deck as one offline HTML file
    prism_stage_check      -> the render gates + contact sheets
    prism_stage_factcheck  -> another model family checks the facts, twice
    prism_stage_rule       -> record fixed / rejected / open per flag
    prism_stage_page       -> the results page for the owner
    prism_stage_import     -> register decks built elsewhere, so the prism page lists them
    prism_stage_launch     -> the whole job as the "prism-motion" orchestrator workflow
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from mcp.types import TextContent, Tool


def _text(data: Any) -> list[TextContent]:
    return [TextContent(type="text", text=json.dumps(data, indent=2, default=str))]


EXPERIMENT = {
    "facts_path": {"type": "string", "description": "Measured experiments: a numbered facts file every run cites unchanged."},
    "scope": {"enum": ["deck", "beats"], "description": "beats = stop after the beat sheet (measured experiments)."},
    "replica": {"type": "integer", "description": "Rerun number: an otherwise identical run, for the noise floor."},
    "label": {"type": "string", "description": "What this run is, e.g. 'proof · reader A · rerun 3'."},
}


def get_tools() -> list[Tool]:
    run = {"run_id": {"type": "string", "description": "From prism_stage_open."}}
    reader = {"reader": {"type": "string", "description": "Reader folder name, as prism_stage_open listed it."}}
    return [
        Tool(name="prism_stage_open", description=(
            "Start or resume a prism MOTION deck: a presenter-paced HTML deck for named readers, authored scene by "
            "scene on okuro's stage. Say WHAT the deck should carry (brief; prism researches it) or give a source "
            "(an okuro artifact or a file), and TO WHOM (okuro-people, optionally through a channel). Returns the run "
            "folder, the reader folders and THE METHOD — follow it yourself, end to end, as one continuous line of "
            "thought. With run_id alone it resumes that run."),
            inputSchema={"type": "object", "properties": {
                "run_id": {"type": "string", "description": "Resume this run (everything else is then ignored)."},
                "brief": {"type": "string", "description": "What the deck should carry, in the owner's words. Enough on its own: the method starts with research."},
                "artifact_id": {"type": "string", "description": "okuro artifact id of the source."},
                "source_path": {"type": "string", "description": "A text file as the source, instead of an artifact."},
                "recipients": {"type": "array", "description": "One deck per recipient, as the people picker gives them.",
                               "items": {"type": "object", "required": ["person_id"], "properties": {
                                   "person_id": {"type": "string"}, "channel_id": {"type": "string"}}}},
                "readers": {"type": "array", "items": {"type": "string"},
                            "description": "okuro-people ids or names, one deck per reader (recipients without a channel)."},
                "kit": {"type": "string", "description": "Design kit folder (tokens.css + kit.json). Empty = each reader's brand kit, else okuro's neutral kit."},
                "purpose": {"type": "string", "description": "What the decks are for, who presents, the situation, the language. Binding when given; otherwise derived from the brief."},
                **EXPERIMENT,
            }}),
        Tool(name="prism_stage_reader", description=(
            "What okuro-people knows one reader asks for: their operations (each an instruction with its guarantee) "
            "and, per topic of the run's source, how deep, how much jargon, explain or skip, and on what basis. "
            "These bind the deck. Call it in step 2, after source.txt exists."),
             inputSchema={"type": "object", "required": ["run_id", "reader"], "properties": {**run, **reader}}),
        Tool(name="prism_stage_cleanroom", description=(
            "Measured experiments: write one reader's beat sheet (ledger.txt, show.js, meta.json) in a CLEAN ROOM — "
            "one call with every input inline and no tools, MCP, CLAUDE.md or memory, so the author sees nothing but "
            "its inputs. The run must be opened with scope 'beats'. Takes several minutes."),
             inputSchema={"type": "object", "required": ["run_id", "reader"], "properties": {
                 **run, **reader, "model": {"type": "string", "description": "default opus (the strategic tier)"}}}),
        Tool(name="prism_stage_build", description="Build one reader's deck (<reader>/deck/index.html) from its beat sheet, scenes and the run's design kit.",
             inputSchema={"type": "object", "required": ["run_id", "reader"], "properties": {**run, **reader}}),
        Tool(name="prism_stage_check", description=(
            "Render-check one reader's built deck headless: every click and both glide directions. Returns the gate "
            "summary, the clicks that failed and the contact-sheet paths to LOOK at. Takes one to three minutes."),
             inputSchema={"type": "object", "required": ["run_id", "reader"], "properties": {**run, **reader}}),
        Tool(name="prism_stage_factcheck", description=(
            "Independent fact check of one reader's deck by a model from ANOTHER family than yours, run twice in "
            "parallel and merged. Returns CORE coverage, distortion flags and profile flags. Rule on every flag "
            "with prism_stage_rule. Takes several minutes; use job_start if your client times out."),
             inputSchema={"type": "object", "required": ["run_id", "reader"], "properties": {
                 **run, **reader,
                 "author_provider": {"type": "string", "description": "Your provider family (claude, codex, antigravity); the checker is another one. Default claude."},
                 "runs": {"type": "integer", "description": "Independent runs to merge (default 2)."}}}),
        Tool(name="prism_stage_rule", description=(
            "Record your ruling on fact-check flags: status fixed (with fixed_to), rejected (with the source quote "
            "that rules it out) or open. The results page shows every ruling."),
             inputSchema={"type": "object", "required": ["run_id", "reader", "rulings"], "properties": {
                 **run, **reader,
                 "rulings": {"type": "array", "items": {"type": "object", "required": ["quote", "status", "ruling"],
                             "properties": {"quote": {"type": "string"}, "fact": {"type": "string"},
                                            "status": {"enum": ["fixed", "rejected", "open"]},
                                            "ruling": {"type": "string"}, "fixed_to": {"type": "string"},
                                            "origin": {"type": "string"}}}}}}),
        Tool(name="prism_stage_page", description="Write the run's results page (index.html in the run folder): gates, flags and rulings, reader models, contact sheets, links to each deck.",
             inputSchema={"type": "object", "required": ["run_id"], "properties": {**run}}),
        Tool(name="prism_stage_import", description=(
            "Register motion decks built outside a run (each a folder with index.html and, optionally, check/) as ONE "
            "run, so the prism page lists them. Files are copied; the originals stay."),
             inputSchema={"type": "object", "required": ["decks", "label"], "properties": {
                 "decks": {"type": "array", "items": {"type": "object", "required": ["dir", "reader"], "properties": {
                     "dir": {"type": "string"}, "reader": {"type": "string"}, "title": {"type": "string"},
                     "input": {"type": "string", "description": "folder with show.js / meta.json / ledger.txt"}}}},
                 "label": {"type": "string", "description": "what this group of decks is, e.g. 'Northwind board · two readers'"},
                 "source": {"type": "string", "description": "where the source came from"}}}),
        Tool(name="prism_stage_launch", description=(
            "Run the whole job unattended as the 'prism-motion' orchestrator workflow: one agent researches (for a "
            "brief), decides, writes and checks a deck for every reader. Returns the run id, the task id and its page."),
             inputSchema={"type": "object", "properties": {
                 "run_id": {"type": "string", "description": "An already opened run."},
                 "brief": {"type": "string"}, "artifact_id": {"type": "string"}, "source_path": {"type": "string"},
                 "recipients": {"type": "array", "items": {"type": "object", "required": ["person_id"], "properties": {
                     "person_id": {"type": "string"}, "channel_id": {"type": "string"}}}},
                 "readers": {"type": "array", "items": {"type": "string"}},
                 "kit": {"type": "string"}, "purpose": {"type": "string"}, **EXPERIMENT}}),
    ]


async def handle_tool(name: str, arguments: dict) -> list[TextContent]:
    try:
        return await _dispatch(name, arguments)
    except Exception as e:  # noqa: BLE001 — an MCP tool reports, it does not crash the server
        return _text({"error": f"{type(e).__name__}: {e}"})


def _run_args(a: dict) -> dict:
    return {"artifact_id": str(a.get("artifact_id") or "").strip(), "source_path": str(a.get("source_path") or "").strip(),
            "brief": str(a.get("brief") or ""), "readers": a.get("readers") or [], "recipients": a.get("recipients") or [],
            "kit": str(a.get("kit") or "").strip(), "purpose": str(a.get("purpose") or ""),
            "facts_path": str(a.get("facts_path") or "").strip(), "scope": str(a.get("scope") or "deck"),
            "replica": int(a.get("replica") or 0), "label": str(a.get("label") or "")}


async def _dispatch(name: str, a: dict) -> list[TextContent]:
    from okuro.prism.stage import runs

    if name == "prism_stage_open":
        run_id = str(a.get("run_id") or "").strip()
        run = runs.load_run(run_id) if run_id else runs.open_run(**_run_args(a))
        return _text({"run_id": run.run_id, "run_dir": str(run.dir), "readers": run.readers,
                      "kits": {r: run.kit_for(r) or "okuro (neutral)" for r in run.readers},
                      "research_first": (run.dir / "brief.txt").exists() and not (run.dir / "source.txt").exists(),
                      "method": runs.method_for(run)})

    if name == "prism_stage_launch":
        from okuro.prism.stage.workflow import launch
        return _text(await asyncio.to_thread(launch, run_id=str(a.get("run_id") or "").strip(), **_run_args(a)))

    if name == "prism_stage_import":
        run = runs.import_decks(a.get("decks") or [], label=str(a.get("label") or "").strip(),
                                source=str(a.get("source") or "imported"))
        return _text({"run_id": run.run_id, "readers": run.readers, "run_dir": str(run.dir)})

    run = runs.load_run(str(a.get("run_id") or "").strip())

    if name == "prism_stage_page":
        from okuro.prism.stage.results import write_page
        return _text({"page": str(await asyncio.to_thread(write_page, run))})

    reader = str(a.get("reader") or "").strip()
    rdir = run.reader_dir(reader)
    deck = rdir / "deck"

    if name == "prism_stage_reader":
        import json as _json
        from okuro.prism.stage.readers import reader_topics
        f = rdir / "reader.json"
        view = _json.loads(f.read_text()) if f.exists() else {"operations": {}, "topics": []}
        src = run.dir / "source.txt"
        person = _json.loads((run.dir / "run.json").read_text()).get("recipients", {}).get(reader, {}).get("person_id")
        if person and src.exists():
            view["topics"] = await asyncio.to_thread(reader_topics, person, src.read_text())
            f.write_text(_json.dumps(view, indent=1, ensure_ascii=False))
        return _text(view | ({} if src.exists() else {"note": "no source.txt yet: topics follow once it exists"}))

    if name == "prism_stage_cleanroom":
        from okuro.prism.stage.cleanroom import beats
        receipt = await asyncio.to_thread(beats, run, reader, model=str(a.get("model") or "opus"))
        return _text({k: v for k, v in receipt.items() if k != "report"} | {"report": receipt.get("report", "")[:1500]})

    if name == "prism_stage_build":
        from okuro.stage import build
        out = await asyncio.to_thread(build, deck, rdir, run.kit_for(reader) or None)
        return _text({"built": str(out), "kb": round(out.stat().st_size / 1024)})

    if name == "prism_stage_check":
        from okuro.stage import check, passed
        # Blocking work runs in a plain thread: the sync Playwright API refuses to start inside a
        # running event loop, and every caller here (MCP server, its offload workers, the CLI) has one.
        res = await asyncio.to_thread(check, deck / "index.html", deck / "check",
                                      source=run.dir / "source.txt", show=rdir / "show.js")
        failing = [{k: b[k] for k in ("label", "offstage", "clipped", "overlap", "stray_numbers")}
                   for b in res["beats"] if b["offstage"] or b["clipped"] or b["overlap"] or b["stray_numbers"]]
        return _text({"passed": passed(res["summary"]), "summary": res["summary"], "failing_clicks": failing,
                      "reverse_mismatch": {"forward": res["reverse_forward_mismatch"],
                                           "backward": res["reverse_backward_mismatch"]},
                      "errors": res["errors"][:10],
                      "look_at": [str(deck / "check" / "rest-sheet.png"), str(deck / "check" / "motion-sheet.png")]})

    if name == "prism_stage_factcheck":
        from okuro.stage.factcheck import factcheck
        res_file = deck / "check" / "results.json"
        if not res_file.exists():
            return _text({"error": "run prism_stage_check first — the fact check reads the rendered screen text"})
        if not (run.dir / "source.txt").exists():
            return _text({"error": "no source.txt — write the research dossier first (method step 0)"})
        facts = run.dir / "facts.txt"
        fc = await asyncio.to_thread(factcheck, run.dir / "source.txt", rdir / "recipient.txt", rdir / "show.js",
                                     res_file, facts=facts if facts.exists() else None,
                                     author_provider=str(a.get("author_provider") or "claude"),
                                     runs=int(a.get("runs") or 2))
        state = runs.rulings(run, reader)
        state["rounds"].append({k: v for k, v in fc.items() if k != "raw"})
        runs.factcheck_file(run, reader).write_text(json.dumps(state, indent=1, ensure_ascii=False))
        return _text({k: v for k, v in fc.items() if k != "raw"} | {"round": len(state["rounds"]),
                     "next": "rule on every flag with prism_stage_rule: fix it at its origin, or reject it with the source quote"})

    if name == "prism_stage_rule":
        new = a.get("rulings") or []
        bad = [i for i, r in enumerate(new) if not isinstance(r, dict) or not str(r.get("quote") or "").strip()
               or r.get("status") not in ("fixed", "rejected", "open") or not str(r.get("ruling") or "").strip()
               or (r.get("status") == "fixed" and not str(r.get("fixed_to") or "").strip())]
        if bad:
            return _text({"error": f"rulings {bad} are incomplete: each needs quote, status fixed|rejected|open, "
                                   "ruling, and fixed_to when fixed. Nothing was recorded."})
        state = runs.rulings(run, reader)
        state["rulings"].extend(new)
        runs.factcheck_file(run, reader).write_text(json.dumps(state, indent=1, ensure_ascii=False))
        return _text({"recorded": len(new), "total": len(state["rulings"]),
                      "open": len([r for r in state["rulings"] if r.get("status") == "open"])})

    return _text({"error": f"unknown tool {name}"})
