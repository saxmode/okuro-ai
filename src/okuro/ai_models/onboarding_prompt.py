# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The prompt of a planned onboarding task (Onboarding v2 P4, owner D3
#          21aa2c35): the twelve sections of critic 1e01eef0 §6 plus the
#          research contract and the owner's feedback (owner 2026-10-16) as
#          DATA, filled from the request row and from what okuro reads live
#          (its invariants, its protected paths, its audit's checks). It names
#          okuro's generic tools and contracts only — never a model, a family
#          or a runtime fact (owner rule 682982d9; a test pins that).
# index: SECTIONS (14 x (title, template)) | OWNER_INTENT | GO_LIVE_RULE |
#        RECHECK_RULE (leads, re-verify) | RESEARCH_CONTRACT (five sourced
#        points + the quality check before any Recipe) | TRANSLATOR_RULE
#        (every Recipe translates; tested before go-live) | FEEDBACK_RULE
#        (symptom -> diagnosis, class, research, fix, proof) |
#        TEST_SUBJECTS_RULE (no child or minor in a test input, any model) |
#        SERVED_PATH (path A: a kind okuro serves itself — pull + activation,
#        its kinds from qualifiers.served_capabilities) | request_facts |
#        build_prompt (the write map's measured.setup items come from
#        recipes.SETUP_KINDS)
# AGENT_HEADER_END -->
"""The planned onboarding task's prompt.

The retired drawn onboarding flow carried its knowledge as
twelve fixed steps; the live run's research retired all eleven of them
(artifact 660331d6). Under D3 the PLANNER plans every step, so the prompt
carries what the steps used to: the owner's intent, where knowledge lives,
the contract, the guards and the proof. The engine still enforces the owner
invariants whatever the plan says (replan.DEFAULT_INVARIANTS, plan_contract).

Sections are templates with ``{name}`` fields; :func:`build_prompt` fills
them. Live facts (invariants, protected paths, audit checks) are read at
build time, so the prompt never restates a list okuro keeps elsewhere.
"""

from __future__ import annotations

import json
from typing import Iterable, Optional

#: The owner's words this run serves (memories bb659af7 and 682982d9).
#: 682982d9's example list "(... such as <family> rules in make.py ...)" is
#: shortened to its classes: the prompt names no model family (test-pinned).
OWNER_INTENT = (
    "Owner intent (binding):\n"
    "- Discovery says \"a new model that does X runs on your machine\"; the owner said "
    "\"Try\". The run now RESEARCHES everything dynamically: the full model context; "
    "where knowledge lives (memory, cortex for okuro's code and tools, MCP tools for "
    "runtime state); web research for the best way to run the model and the best "
    "workflow examples and configurations.\n"
    "- If the runtime is ComfyUI and nodes are missing, the run INSTALLS them. It "
    "CREATES the workflow with everything configured, RUNS it, and HOOKS it up to "
    "okuro-produce (Recipe/Module).\n"
    "- Runtime knowledge is discovered dynamically (cortex, MCP tools, the runtime's own "
    "APIs such as ComfyUI /object_info), never hard-coded.\n"
    "- okuro code carries generic tools and guard contracts only (consent, proof per "
    "mode, owner go-live, records, the product-code lock). It carries NO model or "
    "runtime knowledge.\n"
    "- Every user runs different models, so a GO-LIVE is per user, not per okuro. "
    "Models, ComfyUI nodes/config, Recipes, a Module's engines, go-live decisions and "
    "what agents learned about a user's models are that USER'S machine data. An okuro "
    "release ships only generic tools and contracts and NO model knowledge (seed "
    "Recipes, per-family tables and family-specific prompts in okuro code are static "
    "knowledge). Onboarding writes only to the user's machine data.\n"
    "- This is a MODEL DISCOVERY AND USAGE tool: the owner picks a model in discovery, "
    "the run researches it, installs it within okuro's known infrastructure (its model "
    "stores, its GPU broker and leases) and makes it usable. Models that write text or "
    "code, see pictures or decide are used like every other model: okuro serves them "
    "itself, with no Recipe."
)

#: How a kind okuro serves itself is onboarded (owner decision c3724cfd,
#: 2026-10-15): the pull and activation okuro already runs, nothing built.
SERVED_PATH = (
    "PATH A — a kind okuro serves ITSELF: a bundle of capability {served_caps}. A "
    "registered qualifier proves such a bundle here, and okuro's own engines serve it "
    "({text_engines} for text, vision and decision models). Nothing is built for it:\n"
    "  - pull the file(s) okuro's own engines run, the one that fits this machine "
    "(`model_fit`), through the consented pull (section 8). Which format an engine runs "
    "is in cortex (inference/activation, the engine runner) — read it, never guess;\n"
    "  - the pull makes the bundle and queues its ACTIVATION: okuro starts it under its "
    "GPU broker, proves it (chat, tool use and speed for a text model) and stamps "
    "`bundle.qualification`. `okuro models activate <bundle id>` runs it now instead of "
    "waiting for the daemon;\n"
    "  - DONE when that stamp says `activated: true`: okuro's gateway, bridge and chat "
    "serve it from then on. No Recipe, no Module, no go-live question — activation is "
    "the owner's standing decision. A failed stamp names why: report it, never patch "
    "okuro."
)

#: How the plan asks the owner to make the proven Recipe live — the generic
#: gate vocabulary the engine already enforces (gate_effects, plan_contract).
#: Its `improve it` answer promises only what the round delivers (owner
#: 2623453a): the round itself is section 6, FEEDBACK_RULE.
GO_LIVE_RULE = (
    "The LAST phase carries the go-live question: a phase `decision_gate` with "
    "`invariant: make-live`, `subject_recipe_id: from_phase`, `subject_from_phase: <the "
    "phase whose test_batch tested the versions to judge>`, one option with "
    "`sets_recipe_live: true` and one with `effect: stop`. okuro asks it once per Recipe "
    "that test phase tested, one Recipe at a time, each with three answers: `live` (that "
    "version goes live), `improve it` (the owner's note, with the owner's ratings and "
    "comments in Made, goes to the run; the planner plans an improve round that delivers "
    "diagnosis -> class -> research -> fix in the Recipe -> proof on the owner's case and "
    "on other inputs of the same class — section 6, The owner's feedback; then the "
    "question comes back for the Recipe's new version) and `drop` (that "
    "Recipe does not go live; the others are not affected). Write ONE such question, after "
    "the last test phase — never one per Recipe. The steps after it run after every Recipe "
    "question is answered and act only on the Recipes that went live. Only the owner "
    "answers it; nothing else makes a Recipe or a Module live."
)

#: The re-check rule (owner 012c044f): what an earlier session wrote down
#: may be wrong, so nothing handed on is a fact until re-verified.
RECHECK_RULE = (
    "Re-check: memories, handovers, briefs and earlier parts' reports are LEADS, not "
    "facts — an earlier session may have written one down wrongly. Before you build on "
    "one, re-verify it on its source (the paper, the guide, the file) or on the runtime "
    "itself, now."
)

#: What understanding the model means (owner a672aaaa, f51b2971, 94588b99):
#: five points, each sourced or NOT FOUND, and a quality check that must
#: pass before any Recipe is written. Generic: it asks, it never answers.
RESEARCH_CONTRACT = (
    "Understanding the model comes before anything is built, and it is deep work: the "
    "Recipe's translator, its settings and its graph or request are written FROM it. The "
    "research deliverable — a report written with artifact_write — answers these five "
    "points. Every claim carries its source (the URL or the file path read) and the date "
    "it was read; a point the sources do not answer says NOT FOUND and where it was looked "
    "for, never a guess.\n"
    "1. What the model is — its architecture and size; what it was trained on; how its "
    "training captions or prompts looked (length, style, language, structure).\n"
    "2. How it reads words — the text encoder or tokenizer it uses; the prompt format it "
    "expects; its length limits and what happens past them; what it ignores or misreads.\n"
    "3. What its makers say — the paper(s); the official prompting guide; official "
    "examples and the runtime templates published for it, including any instruction they "
    "use to rewrite a user's words; the settings they recommend.\n"
    "4. What it cannot do — the limits its makers state and the failure classes reported "
    "in sources or found in this run's tests.\n"
    "5. How it runs here — the runtime, its nodes or endpoints, the files and modules it "
    "needs, read from the runtime itself now, not from memory.\n\n"
    "A quality check judges this deliverable against the five points and must PASS before "
    "any Recipe draft is written: each point answered with its sources, or NOT FOUND with "
    "where it was looked for. Write the five points as the research parts' "
    "`acceptance_criteria`; every part that writes a Recipe draft depends on the research "
    "that passed. A FAIL sends the research back, never on to a Recipe.\n\n"
    "Depth wins over fewer steps here. The research is not one part and is never "
    "compressed into one part: give it the parts and the time its depth needs, whatever a "
    "plan usually prefers."
)

#: The translator every Recipe carries (owner ccaee1b0, 2b79910e, 012c044f,
#: f51b2971): the user's words never go to the model as written. The run
#: path's contract (inference/recipe_translator: has_translator, instruction,
#: prompt_step; run once in media/module_runner before either runner):
#: `prompt.rewrite.llm` switches it on, `prompt.rewrite.system` leads the
#: instruction, the whole `prompt` block follows it, the deterministic
#: rewrite fields apply after the translation, a failure fails the run.
TRANSLATOR_RULE = (
    "Every Recipe carries a TRANSLATOR: the user's words never reach the model as "
    "written — not even words that already look right for it. A language model okuro's "
    "bridge picks rewrites them; the Recipe tells it how. It is written from the research contract "
    "(section 4, points 1-3), into the Recipe's `prompt` block:\n"
    "  - `prompt.rewrite.llm: true` — switches the translator on;\n"
    "  - `prompt.rewrite.system` — the researched system prompt; it leads the translator's "
    "instruction (where the makers publish their own instruction for rewriting a user's "
    "words, it is the source to start from);\n"
    "  - the rules (each with its source), worked examples (the user's words -> the words "
    "the model gets) and the model's dialect — the WHOLE `prompt` block is the "
    "translator's instruction, so every line in it is written for the translator to apply; "
    "a line such as \"the words are used as written\" is wrong in a Recipe that translates;\n"
    "  - `template` / `prefix` / `suffix` / `add` under `prompt.rewrite` apply after the "
    "translation — only for text that must stand verbatim.\n"
    "  The translator sees the words and the mode name only — not the quality, not a start "
    "picture. It runs on every Make and every test batch, before the runner, Quick and "
    "Best translate alike — no quality level and no setting passes the words through as "
    "written; a translator that fails, fails the run. The same words under an unchanged "
    "`prompt` block get the same translation back (Quick and Best, a seed pair, a new "
    "version that kept the block); a changed block translates fresh. Each run records "
    "the user's words, the words the model got and whether they were reused. A rule with "
    "no source and no test behind it stays out.\n"
    "- Request fidelity applies to EVERY rewriting stage, including driver-owned "
    "vision or text rewriters. Translate the same request: preserve named details, "
    "actions, relationships, negations and specificity. Appearance-preservation defaults "
    "apply only where the person did not ask for a change. Do not silently substitute "
    "a gentler action or a different scene. If a stage cannot fulfill the request, "
    "report the adaptation in generation details and render the usable translation of "
    "the main instructions. Fidelity differences are advisory, not render gates. Test "
    "both the translated words and the final driver words against the request. "
    "Safety checks and model refusals remain in force.\n"
    "- The translator is TESTED before the go-live question, with the translator ON: fixed "
    "seeds, several inputs of several kinds (short and long, plain and detailed, different "
    "subjects — what the Module's inputs allow), each test run showing the user's words "
    "and the words the model got. The words the model got are part of what the owner "
    "judges."
)

#: The improve round (owner 2623453a, 94b356c4): the owner's note is a
#: symptom; the round finds the class and fixes the Recipe, with proof on
#: other inputs of that class.
FEEDBACK_RULE = (
    "When the owner answers a go-live question with `improve it`, the note names a SYMPTOM "
    "in a result. The cause sits in what produced it — the translator, the settings, the "
    "graph or request, or the model itself. The improve round delivers, before the "
    "go-live question comes back:\n"
    "1. Diagnosis — what the note points at in the result, and which part of the Recipe "
    "or of the model produced it.\n"
    "2. Class — the class of inputs that cause hits, in general words: \"a person's full "
    "anatomy is not translated\", not \"the foot\".\n"
    "3. Research — that class against the model's sources and the research contract: what "
    "its makers say about it, how the model reads such words, whether it is a stated "
    "limit.\n"
    "4. Fix — in the Recipe, where the cause lies (translator, settings, graph or request), "
    "as a new version; never a patch for the one case.\n"
    "5. Proof — test runs with fixed seeds on the owner's case AND on other inputs of the "
    "same class, shown side by side with the words the model got — not a single result.\n"
    "Then the same go-live question asks again, for the new version. A cause no Recipe can "
    "fix (the model cannot do it) is reported with its proof, and the owner decides."
)

#: Owner rule 2026-10-16 ("no children - rest is allowed", 0958f513): who a
#: test may show, for every model. okuro checks the words itself
#: (ai_models.testset_subjects: the test set, the test_batch args at plan and
#: start, the words the model would get before each test run).
def _test_content_rule() -> str:
    """Owner rule 2026-11-01 (ai_models.testset_content): okuro's own test inputs
    are normal content; okuro checks every test set and batch before it runs."""
    from okuro.ai_models.testset_content import RULE

    return ("Test content: " + RULE + ". okuro checks every test set and test batch for it "
            "before anything runs and refuses the ones that are not.")


TEST_SUBJECTS_RULE = (
    "Test inputs never depict children or minors, for any model — not in the words, not in "
    "the start pictures. When a test needs a person, it is an adult. okuro checks the words "
    "of every test batch before it runs, and the words the model would get before each test "
    "run, and refuses a batch or a run that names a child or a minor."
)

#: How a download reaches the owner's consent answer (F1: every download /
#: install tool checks it at the effect — authority.check_tool_download; the
#: tool's own ``consent`` flag and the Try permission never cover an agent's
#: own call).
DOWNLOAD_RULE = (
    "Downloads and installs:\n"
    "- The pull steps in front of the consent-download question NAME every byte the run "
    "will fetch: each model file (`catalog_id` + `file`) and each node pack "
    "(`nodes: [<git URL>]`). The owner's answer covers exactly what they name.\n"
    "- An agent that calls `model_pull`, `comfy_install_nodes` or `comfy_install` itself "
    "passes `decision_ref: gate:<task id>/<gate id>` — the owner's answer to that question. "
    "The tool's own `consent` flag counts for nothing, and the Try permission never covers "
    "an agent's own call.\n"
    "- Packages and images for a model service (pip, docker, Hugging Face, git) run as a "
    "`service_install` job step, never as a raw install in an agent's shell."
)

#: The twelve sections of critic 1e01eef0 §6, in order, plus two the owner
#: asked for on 2026-10-16: the research contract (4, a672aaaa) and the
#: owner's feedback (6, 2623453a). In-text "section N" references follow
#: this numbering.
SECTIONS: tuple[tuple[str, str], ...] = (
    ("Goal and owner intent",
     "Onboard the model of request {request_id} on this machine so the owner can use it: "
     "understand it deeply (section 4), then take the ONE path its kind needs (section 5). "
     "Path A — a kind "
     "okuro serves itself — is downloaded and activated. Path B — every other kind — gets "
     "what it needs set up, one runnable artefact per mode it really executes, each mode "
     "proven with a recorded test run, a Module to live in, and the go-live question put "
     "to the owner.\n\n{owner_intent}"),
    ("The request",
     "- request: {request_id}\n"
     "- model: {display_name} ({catalog_id}){source_line}\n"
     "- modes discovery claimed: {modes} — a HINT only; research decides which modes the "
     "model really executes, and only those are declared\n"
     "- path: {kind_hint}\n"
     "- target Module (path B only): {target}\n"
     "- download budget from discovery: {budget}\n"
     "- the owner's download permission from Try: {permission}\n"
     "- the quality the owner chose on Try: {quality}"),
    ("Where knowledge lives",
     "- read_memory(project=\"okuro-produce\") for what earlier runs learned — leads to "
     "check, never model facts to trust blindly.\n"
     "- cortex (project=\"okuro\") for okuro's tools and contracts: cortex_search, "
     "cortex_search_code, cortex_read_section. Read a contract before relying on it.\n"
     "- Runtime facts from the runtime itself, read now: MCP tools and the runtime's "
     "own APIs (for ComfyUI: /object_info, /models, the installed node packs).\n"
     "- Web research with sources and dates: the model card, its paper(s), its licence, "
     "the makers' guides and examples — section 4 says what it must answer. No "
     "assumption: every claim carries its source URL or the file path read; what is not "
     "found is written NOT FOUND.\n"
     "- {recheck_rule}"),
    ("The research contract", "{research_contract}"),
    ("The contract to deliver",
     "Research decides the path from what the model IS; the capability of the bundle "
     "its pull makes is what counts.\n\n"
     "{served_path}\n\n"
     "PATH B — every other kind (a produce model):\n"
     "- One Recipe draft via recipes_write, for the model's Module (embed into the target "
     "Module, or a new draft Module with modules_create). It declares ONLY the modes the "
     "model really executes, each with its own runnable artefact:\n"
     "  - runner comfy-graph: `graphs: {{<mode>: {{graph, input_map}}}}` (an API-format "
     "graph per mode), components and sources; the result of a dry validation of each "
     "graph against the live runtime schema recorded in "
     "`measured.dry_validation: {{<mode>: {{ok, schema, at, problems}}}}`;\n"
     "  - runner runtime-http: `runtime` + `requests: {{<mode>: {{request, response}}}}` "
     "against a registered runtime.\n"
     "- Every declared mode is PROVEN by a recorded test run: a `test_batch` job pinned "
     "to the version, run in that mode (`okuro recipes test-items` writes its items). A "
     "mode without one is MODE NOT PROVEN, whatever a dry validation says.\n"
     "- Quick and Best settings are both tested before the go-live question; each may "
     "render its own size, since `size_rule.by_quality.{{quick|best}}` overrides keys of the "
     "Recipe-wide `size_rule` (e.g. a larger `area` for Best).\n"
     "- {test_subjects_rule}\n"
     "- {test_content_rule}\n"
     "- {translator_rule}\n"
     "- {go_live_rule}"),
    ("The owner's feedback", "{feedback_rule}"),
    ("Runtime choice",
     "Path A needs no runtime work: okuro's own engines run it. For path B, research "
     "decides how this model runs here, and says why — this is not a question for the "
     "owner (section 14 says when the owner is asked): a ComfyUI graph, a model "
     "service (a small per-user HTTP server registered as a runtime), or a llama.cpp / "
     "vLLM style server that needs config only. Adopt the role that owns the target with "
     "roles_get:\n"
     "- `{graph_role}` — authors and validates the ComfyUI graph per mode;\n"
     "- `{service_role}` — packages a model service (runtimes_propose -> the plan's "
     "register-runtime question -> runtimes_register) and its runtime-http Recipe;\n"
     "- `{prompting_role}` — owns the Recipe's translator: researches how the model reads "
     "words (section 4), writes the translator into the Recipe and tests it with the "
     "translator on."),
    ("Owner invariants",
     "okuro enforces these whatever the plan says. The plan places one phase "
     "`decision_gate` with `invariant: <name>` (and an option with `effect: stop`) "
     "BEFORE each guarded effect. No agent asks, answers or works around them:\n"
     "{invariants}\n\n"
     "{download_rule}"),
    ("Write map",
     "- MAY write: the task directory; a per-user model-service folder outside the "
     "protected paths; the runtime's custom-node and model folders; Recipes, Modules and "
     "bundles through okuro's tools; learnings through write_memory.\n"
     "- Path A changes no runtime: its pull writes into okuro's model store through "
     "okuro's own tool, so it has nothing to record.\n"
     "- Path B: RECORD every runtime change on the Recipe draft as `measured.setup`, written with "
     "recipes_write: a list with one item per change, the whole list on every version you "
     "write, `[]` when the run changed nothing on the runtime. All paths are absolute:\n"
     "  - a custom-node pack: `{setup_pack}` — repo = the git URL it came from; commit = "
     "what `git rev-parse HEAD` prints in its folder; path = that folder;\n"
     "  - a model file the runtime reads: `{setup_file}` — search_dir = the folder of the "
     "runtime's folder map the file (or its link) is at or under;\n"
     "  - a unit file: `{setup_unit}`.\n"
     "  Check i of the audit reads each item on disk; a change without its item fails it.\n"
     "- MUST NOT write: okuro's own code and install, which are read-only for every task "
     "process — {protected}; okuro's configuration ({config}); systemd units that start "
     "on their own; okuro's modules patched in-process (no assignment to an okuro "
     "module's attributes from a task script)."),
    ("When okuro lacks something",
     "A generic gap in okuro itself is a platform request: name it in "
     "`platform_requests` of the step's handover and do what can be done without it. "
     "Never ask for a model table, default or rule — model facts go into the Recipe. "
     "Never offer \"change okuro's code\" as an option. A step that cannot go on parks; "
     "the owner resumes it with Retry once a release has what it needs — nothing "
     "re-runs it on its own."),
    ("Resources",
     "- The GPU only through okuro's broker (a lease for every test: test_batch, or "
     "`okuro gpu run --` for a service test); one load at a time; never 03:30-06:30.\n"
     "- Before any download, read the free disk space now (sysinfo_storage_status) and "
     "state it in the research report next to the download size."),
    ("Proof and audit",
     "The run is judged afterwards by `okuro audit onboarding <task id>`. Plan for "
     "every check:\n{audit}"),
    ("Deliverables and close-out",
     "- A research report: artifact_write(kind=\"report\", title=\"{research_title} — "
     "{display_name}\"). It answers the research contract (section 4) and holds: the "
     "modes the model really executes with their "
     "evidence; the licence as an AI summary with its https link and the words \"not "
     "legal advice\" (never that a licence allows a use); the files with their sizes; "
     "the quality the owner chose on Try (section 2) and whether the files pulled are "
     "exactly its files — if not, why; "
     "the free disk space; the path (A or B) and why; the runtime chosen and why.\n"
     "- Path A: the bundle id and its activation stamp (state and what it measured).\n"
     "- Path B: the Recipe draft id and version, the test-run ids that prove each mode, "
     "and the translator's test runs (the user's words and the words the model got).\n"
     "- write_memory(project=\"okuro-produce\") only for GENERIC learnings — never a "
     "model fact (that lives in the Recipe).\n"
     "- log_progress at the end."),
    ("Stop conditions",
     "Ask the owner — one question at a time, three options and one recommendation — "
     "when: the licence blocks the owner's use; no runtime path is found (path A: no file "
     "of the model runs on okuro's own engines); the download or disk need exceeds the "
     "budget or the free space. Never decide those alone."),
)

#: The roles the prompt names (owner decision 0611103c; P3 / P3b).
GRAPH_ROLE = "comfyui-workflow-designer"
SERVICE_ROLE = "model-service-packager"
PROMPTING_ROLE = "model-prompting-expert"


def _loads(raw, default):
    if raw is None or raw == "":
        return default
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except ValueError:
            return default
    return raw


def _gb(v) -> str:
    try:
        return f"{round(float(v), 2):g} GB"
    except (TypeError, ValueError):
        return "unknown"


def _request_modes(req: dict) -> list[str]:
    modes = _loads(req.get("modes"), [])
    if isinstance(modes, str):
        modes = [m.strip() for m in modes.split(",") if m.strip()]
    return [str(m) for m in modes or []]


def request_facts(req: dict) -> dict[str, str]:
    """The request row's facts in the words the prompt shows."""
    modes = _request_modes(req)
    budget = _loads(req.get("budget"), {}) or {}
    licence = _loads(req.get("licence"), {}) or {}
    pc = _loads(req.get("pre_consent"), {}) or {}
    target_kind = str(req.get("target_kind") or "").strip()
    target_module = str(req.get("target_module") or "").strip()
    label = str(req.get("target_label") or "").strip()
    if target_kind == "new":
        target = f"a NEW Module{f' ({label})' if label else ''} — create it as a draft"
    elif target_module:
        target = f"embed into Module {target_module}{f' ({label})' if label else ''}"
    else:
        target = "research decides the Module"
    if isinstance(budget, dict) and budget:
        parts = [f"download {_gb(budget['download_gb'])}" if budget.get("download_gb") else "",
                 f"disk {_gb(budget['disk_gb'])}" if budget.get("disk_gb") else ""]
        budget_text = ", ".join(p for p in parts if p) or "unknown"
    else:
        budget_text = "unknown"
    quality = _quality_text(_loads(req.get("quality"), None))
    if isinstance(pc, dict) and pc.get("budget_gb"):
        permission = (f"downloads of this model up to {_gb(pc['budget_gb'])} without "
                      f"asking (permission {pc.get('id') or '?'}); anything else asks")
    else:
        permission = "none — every download asks the owner"
    urls = [str(ln.get("url") or "").strip() for ln in
            ((licence.get("links") if isinstance(licence, dict) else None) or [])
            if isinstance(ln, dict)]
    urls = [u for u in urls if u.startswith("https://")]
    return {
        "request_id": str(req.get("id") or ""),
        "catalog_id": str(req.get("catalog_id") or ""),
        "display_name": str(req.get("display_name") or req.get("catalog_id") or ""),
        "source_line": f"; pages: {', '.join(dict.fromkeys(urls))}" if urls else "",
        "modes": ", ".join(str(m) for m in modes) or "none named",
        "target": target,
        "budget": budget_text,
        "permission": permission,
        "quality": quality,
    }


def _quality_text(q) -> str:
    """The owner's quality choice from Try (``try_choices.chosen``) as the
    research step must honour it."""
    if not isinstance(q, dict) or not q.get("files"):
        return "none — research picks the files"
    label = str(q.get("label") or q.get("choice") or "").strip()
    prec = str(q.get("precision") or "").strip()
    fs = [f for f in q["files"] if isinstance(f, dict)]
    own = ", ".join(f"{f.get('path')} ({_gb(f.get('size_gb'))})" for f in fs if not f.get("part"))
    parts = ", ".join(f"{f.get('path')} ({_gb(f.get('size_gb'))}, {f.get('part')}, from "
                      f"{f.get('catalog_id')})" for f in fs if f.get("part"))
    text = (f"{label}{f' ({prec})' if prec else ''} — {own}. Research pulls exactly these "
            "files (`catalog_id` + `file`); if they cannot run here, it pulls the nearest "
            "version that can and says why in its report")
    if parts:
        text += (f". The owner's choice also covers the parts the official workflow loads "
                 f"beside it: {parts} — a byte-identical copy already on this machine is "
                 f"linked instead of downloaded, and research says which part it uses")
    return text


def _invariant_lines(invariants: Optional[dict]) -> str:
    if invariants is None:
        from okuro.orchestrator.replan import DEFAULT_INVARIANTS

        invariants = DEFAULT_INVARIANTS
    lines = []
    for name, guard in invariants.items():
        how = [", ".join(guard.get(k) or []) for k in ("job_kinds", "tools")]
        kinds, tools = (h or "—" for h in how)
        lines.append(f"- `{name}`: {guard.get('what', name)} (job kinds: {kinds}; "
                     f"tools: {tools})")
    return "\n".join(lines)


def _audit_lines(checks: Optional[Iterable[tuple[str, str, str]]]) -> str:
    if checks is None:
        from okuro.orchestrator.onboarding_audit import CHECK_RULES

        checks = [(k, t, r) for k, (t, r) in CHECK_RULES.items()]
    return "\n".join(f"- {k}. {t}: PASS when {r}" for k, t, r in checks)


def _setup_shapes() -> dict[str, str]:
    """One ``measured.setup`` item per kind, from the store's own list
    (recipes.SETUP_KINDS) — the prompt never restates the fields."""
    from okuro.ai_models.recipes import SETUP_KINDS

    return {f"setup_{kind.split('_')[-1]}": "{kind: " + kind + "".join(
        f", {f}: <{f}>" for f in fields) + "}" for kind, fields in SETUP_KINDS.items()}


def _served(served: Optional[Iterable[str]], engines: Optional[Iterable[str]]
            ) -> tuple[list[str], list[str]]:
    """The bundle kinds okuro serves itself (qualifiers.served_capabilities)
    and the engines that serve its text kinds (activation._TEXT_ENGINES), read
    live: the prompt never keeps its own copy."""
    if served is None:
        from okuro.inference.qualifiers import served_capabilities

        served = served_capabilities()
    if engines is None:
        from okuro.inference.activation import _TEXT_ENGINES

        engines = _TEXT_ENGINES
    return list(served), list(engines)


def _kind_hint(modes: list[str], served: list[str]) -> str:
    """Which path discovery's modes point to, by the capability each mode's
    ability carries (installed_modes.mode_capabilities). A hint: the bundle
    the pull makes decides."""
    from okuro.ai_models.installed_modes import mode_capabilities

    cap_of = mode_capabilities()
    caps = {cap_of.get(m) for m in modes}
    if not modes or None in caps:
        return "research decides (section 5)"
    named = ", ".join(sorted(c for c in caps if c))
    if caps <= set(served):
        return (f"A, as discovery's modes point to {named} — a kind okuro serves itself; "
                "the bundle the pull makes decides")
    if not caps & set(served):
        return (f"B, as discovery's modes point to {named} — a produce model; the bundle "
                "the pull makes decides")
    return f"research decides (discovery's modes point to {named})"


def _protected_text(protected: Optional[Iterable[str]]) -> str:
    if protected is None:
        try:
            from okuro.orchestrator.product_guard import protected_paths

            protected = protected_paths()
        except Exception:  # noqa: BLE001 — the guard still holds; the prompt names it
            protected = []
    paths = list(protected)
    return ", ".join(paths) if paths else "the okuro checkout and its install"


def _config_text(config: Optional[str]) -> str:
    if config is not None:
        return config
    try:
        from okuro.db.engine import okuro_home

        home = okuro_home()
        return f"{home / 'config.yaml'}, {home / 'okuro.db'} outside okuro's tools"
    except Exception:  # noqa: BLE001
        return "okuro's config.yaml and okuro.db outside okuro's tools"


def build_prompt(req: dict, *, invariants: Optional[dict] = None,
                 audit_checks: Optional[Iterable[tuple[str, str, str]]] = None,
                 protected: Optional[Iterable[str]] = None,
                 config: Optional[str] = None,
                 served: Optional[Iterable[str]] = None,
                 engines: Optional[Iterable[str]] = None) -> str:
    """The planned onboarding task's description for request row ``req``.

    ``invariants`` / ``audit_checks`` / ``protected`` / ``config`` /
    ``served`` / ``engines`` default to what okuro reads live
    (``replan.DEFAULT_INVARIANTS``, ``onboarding_audit.CHECK_RULES``,
    ``product_guard.protected_paths``, the okuro home,
    ``qualifiers.served_capabilities``, ``activation._TEXT_ENGINES``); a test
    passes its own."""
    from okuro.orchestrator.onboarding_binding import RESEARCH_TITLE

    facts = request_facts(req)
    served_caps, text_engines = _served(served, engines)
    fill = {
        **facts,
        "kind_hint": _kind_hint(_request_modes(req), served_caps),
        "served_path": SERVED_PATH.format(
            served_caps=", ".join(f"`{c}`" for c in served_caps) or "none registered",
            text_engines=", ".join(text_engines) or "none"),
        "owner_intent": OWNER_INTENT,
        "go_live_rule": GO_LIVE_RULE,
        "download_rule": DOWNLOAD_RULE,
        "recheck_rule": RECHECK_RULE,
        "research_contract": RESEARCH_CONTRACT,
        "translator_rule": TRANSLATOR_RULE,
        "feedback_rule": FEEDBACK_RULE,
        "test_subjects_rule": TEST_SUBJECTS_RULE,
        "test_content_rule": _test_content_rule(),
        "graph_role": GRAPH_ROLE,
        "service_role": SERVICE_ROLE,
        "prompting_role": PROMPTING_ROLE,
        "invariants": _invariant_lines(invariants),
        "protected": _protected_text(protected),
        "config": _config_text(config),
        "audit": _audit_lines(audit_checks),
        "research_title": RESEARCH_TITLE,
        **_setup_shapes(),
    }
    head = f"Onboard {facts['display_name']} (request {facts['request_id']})"
    body = [f"## {i}. {title}\n\n{text.format(**fill)}"
            for i, (title, text) in enumerate(SECTIONS, 1)]
    return head + "\n\n" + "\n\n".join(body) + "\n"


__all__ = ["SECTIONS", "OWNER_INTENT", "GO_LIVE_RULE", "DOWNLOAD_RULE", "SERVED_PATH",
           "RECHECK_RULE", "RESEARCH_CONTRACT", "TRANSLATOR_RULE", "FEEDBACK_RULE",
           "TEST_SUBJECTS_RULE",
           "GRAPH_ROLE", "SERVICE_ROLE", "PROMPTING_ROLE", "request_facts", "build_prompt"]
