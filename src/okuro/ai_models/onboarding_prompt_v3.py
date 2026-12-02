# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The v3 onboarding instruction (okuro-produce plan v2 §5 A3): the
#          CONTEXT the one agent of the v3 workflow's loop node works from —
#          the owner's intent in his own words, the job, okuro's tools one line
#          each, the Recipe's shape, feedback as a class, the owner moments,
#          worked examples rendered from THIS install's own tested/live
#          Recipes (none on a fresh install: one sentence says so) and a
#          pointer to the gotchas. Not a rule list: no gate, invariant or audit
#          text. Names no model and no runtime family; the runner and quality
#          names are read from the Recipe store's own vocabulary. Used only by
#          the v3 loop node once WP A1 wires it; today's Try path
#          (onboarding_prompt.build_prompt) is untouched.
# index: INTENT_QUOTES (verbatim) | INTENT_DECISIONS | SECTIONS (8 x (title,
#        template)) | TOOL_NAMES / JOB_KINDS / CLI_COMMANDS / HANDOVER_FIELDS
#        (every name the tools section uses; a test checks each against
#        okuro) | EXAMPLES_TITLE / NO_EXAMPLES | example_recipes (the store,
#        ranked by the request) | EXAMPLE_FIELDS (the ALLOW-LIST an example is
#        built from: plain / quoted / omitted per field) | portable_view (the
#        only read of a Recipe row) | QUOTE | render_example (one plain line
#        of okuro's own words + "> " lines of the user's data) | examples_text |
#        MAX_FILES / MAX_PAGES / MAX_MODES + request_facts (every request field
#        capped) | build_instruction
# AGENT_HEADER_END -->
"""The v3 onboarding instruction: context for the loop node's one agent.

The v2 prompt (:mod:`okuro.ai_models.onboarding_prompt`) carried its intent
as a planner's contract: sections of rules, gates and audit checks. v3 hands
one agent a loop — fit, then try / error / fix until a Recipe is tested, then
okuro's own test and the owner's verdict — so it carries context instead: why
the run exists in the owner's words, what okuro offers, what a Recipe is,
and how the user's own Recipes look. Everything model- or runtime-specific is
the user's data (the examples) or the agent's research, never this file.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections import Counter
from typing import Iterable, Optional


#: The owner's words, verbatim (lower case as written). Sources, all
#: okuro-produce decision memories: a7f70a87 (2026-10-16, the definition every
#: instruction serves), ccaee1b0 (2026-10-15, the translator and feedback),
#: 5c6e4d52 (2026-10-21, "here is your bucket").
INTENT_QUOTES: tuple[str, ...] = (
    "on the ability discovery page, i see an ability i want to use in okuro-produce. "
    "i click 'try'. it launches an orchestrator task, that researches the model deeply, "
    "finds a way to run it inside okuro, finds out how to instruct it, what modules are "
    "necessary to run the model. everything precise and deep. then it makes it runnable "
    "inside okuro and runs a test. shows me the test. within the orchestrator task that "
    "onboards the model, i get a result. i say what i think about the result. the comment "
    "from my side needs to be analyzed and needs to go into further investigation what the "
    "class is. in the current system, we had the issue that one foot was not realistic. i "
    "told it this. the problem: it fixed the foot. not that the anatomy was not prompted "
    "(translated) correctly. the intent is that my feedback helps to fix the recipe (where "
    "the prompt is a part of).",
    "the users words must never go directly to the model. that's the whole intent of "
    "okuro-produce",
    "the recipe must not only solve the technical issues. it must translate the "
    "instruction words to be understandable in the most perfect way for the model",
    "here is your bucket, do whatever is needed",
)

#: What the owner decided from those words, in plain words. Sources:
#: ce08cbfc (D1 = A: Try covers every install, no size ceiling) + 5804f341;
#: bb659af7 + bacef2e9 (no model knowledge in okuro); ccaee1b0 item 3 (words
#: too weak); 398be32d insights 2, 3, 7 (additive infrastructure, community
#: knowledge, everything installed discoverable); 0864b398 (any install);
#: 556badae (no gates as the answer to agent behaviour: the text is context,
#: and the owner-moment section closes with "the rest is your call").
INTENT_DECISIONS: tuple[str, ...] = (
    "Try covers all this model needs (files, node packs, a newer runtime version, "
    "packages, an adapter's base model). No size ceiling; only a full disk stops the run.",
    "okuro ships no model knowledge: this run finds it and writes it into this install's "
    "Recipe.",
    "When the user's words are too weak for the model, the user is told: learn what the "
    "model needs from words.",
    "Installs are additive: new ones sit beside what works, troublesome ones are fixed or "
    "replaced, and the next agent finds them.",
    "Any operating system, a GPU or none, any agent provider: read the machine, assume "
    "nothing.",
)

#: Every okuro MCP tool the text names (a test checks each is registered —
#: a rename fails it). Pending renames: the platform-gap line follows WP A5,
#: the runtime-version and installs lines follow WP A8, the hand-over fields
#: and the honest exit may follow WP A1.
TOOL_NAMES: tuple[str, ...] = (
    "infra_map", "infra_snapshot", "infra_provides", "read_memory", "cortex_search",
    "web_search", "web_fetch", "artifact_write", "model_fit", "sysinfo_storage_status",
    "model_pull", "comfy_install_nodes", "comfy_install", "recipes_write", "modules_create",
    "runtimes_propose", "runtimes_register", "subtask_wait_for_job", "write_role_handover",
)
#: okuro job kinds the text names (jobs.kinds).
JOB_KINDS: tuple[str, ...] = ("test_batch", "service_install")
#: okuro CLI commands the text names, as (group, command).
CLI_COMMANDS: tuple[tuple[str, str], ...] = (("recipes", "test-items"), ("jobs", "start"))
#: Fields of a tool's input the text names: (tool, field).
HANDOVER_FIELDS: tuple[tuple[str, str], ...] = (
    ("write_role_handover", "platform_requests"), ("write_role_handover", "owner_questions"),
    ("comfy_install", "revision_action"),
)

EXAMPLES_TITLE = "Worked examples from this install"
#: The examples block on an install with no tested or live Recipe (a fresh
#: install ships none — owner decision bacef2e9).
NO_EXAMPLES = ("This install has no tested or live Recipe yet, so there are no worked "
               "examples: work from the model's own sources.")
#: How many of the user's Recipes the examples show.
EXAMPLE_LIMIT = 3

SECTIONS: tuple[tuple[str, str], ...] = (
    ("Why this run exists",
     "In the words of okuro-produce's designer (the foot is the designer's own example):"
     "\n\n{quotes}\n\nDecided from these words:\n{decisions}"),
    ("The job",
     "You are this run's one agent, taking a model to a tested Recipe on this machine (the "
     "fit step's reading is advice, not a verdict): research "
     "how it runs and reads words, set up what is missing, write the Recipe, test, fix, "
     "test again. The run ends with okuro's own test of the versions "
     "you hand over, then the owner's verdict.\n\n"
     "This run:\n"
     "- request {request_id}: {display_name} ({catalog_id}){pages}\n"
     "- modes discovery saw (a hint): {modes}\n"
     "- Module: {target}\n"
     "- files chosen on Try: {files}\n"
     "- estimate shown at Try: {estimate}"),
    ("okuro's tools",
     "- Infrastructure: `infra_map`, `infra_snapshot`, `infra_provides` show what this machine "
     "has ready: runtimes, versions, node packs and classes, model stores. Read it first.\n"
     "- Knowledge: `read_memory`, `cortex_search`, `web_search`, "
     "`web_fetch`; findings go in a report (`artifact_write`) with sources and dates.\n"
     "- Downloads: `model_pull` into okuro's model store; `model_fit` and "
     "`sysinfo_storage_status` say what fits.\n"
     "- Installs: `comfy_install_nodes` (node packs and their requirements); a model "
     "service's packages as a `service_install` job.\n"
     "- Runtime version: `comfy_install` with `revision_action` (list, plan, build, show, "
     "diff): a new version beside the live one; the Recipe pins the one it was tested on.\n"
     "- Recipe: `recipes_write`, a new version per write; `modules_create` when no Module "
     "fits.\n"
     "- Test: `okuro recipes test-items --test-set <yours>` writes items, `okuro jobs start "
     "test_batch "
     "--args-json @<file>` runs them through Make, `subtask_wait_for_job` parks you "
     "until they settle. Test words are always normal content, never a minor; okuro "
     "refuses others.\n"
     "- Platform gap: what okuro itself lacks goes in `platform_requests` of your hand-over "
     "(`write_role_handover`); carry on without it where you can.\n"
     "- Honest exit: when the model cannot run here, `owner_questions` of your hand-over: "
     "what is missing, your options, one recommendation."),
    ("The Recipe",
     "How one model runs and is instructed in a Module, in versions (draft, tested, live); "
     "`recipes_write` lists every field:\n"
     "- per mode, the runtime's native artefact: a graph with its input map, or a request "
     "with its response map on a registered runtime (`runtimes_propose`, "
     "`runtimes_register`); runners {data_runners};\n"
     "- markers: a target `{{marker, field}}` binds a slot to the one node whose title "
     "carries `in:<marker>`, so re-exports keep working;\n"
     "- an optional driver: Python `pre(request)` and `post(outputs)` in the runtime's own "
     "interpreter, for what data cannot say; code with the owner's rights;\n"
     "- the translator (`prompt` block): with `prompt.rewrite.llm: true` a language "
     "model rewrites the user's words for this model on every Make and test, led by "
     "`prompt.rewrite.system`;\n"
     "- settings per quality ({qualities}), a size rule, sources, weaknesses."),
    ("Feedback is a class, not an instance",
     "The owner's words name a symptom, like the foot above. Find the class of inputs "
     "behind it (the anatomy) and fix the Recipe at that level: translator, settings, graph "
     "or driver. Show the owner's case and other inputs of that class side by side. If the "
     "model cannot do it, show that.\n\n"
     "An adapter (a LoRA) needs its base model: pull it inside the same Try, test the "
     "pair."),
    ("What reaches the owner",
     "Four moments, nothing else:\n"
     "1. Try: licence, quality, what gets downloaded and installed (behind you).\n"
     "2. The verdict on okuro's test: live, improve (with words) or drop. Improve starts "
     "another round with those words; a new Module or runtime version goes live with it.\n"
     "3. An honest exit, \"cannot run here\" with options, only when true.\n"
     "4. A drift alert, later, only on a visible change.\n\n"
     "The rest is your call."),
    (EXAMPLES_TITLE, "{examples}"),
    ("Gotchas",
     "Earlier runs' gotchas, leads to re-check: `read_memory(topic=\"gotcha\", "
     "project=\"okuro-produce\", query=<what you hit>)`."),
)


# --- the request -------------------------------------------------------------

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


def _mode_list(value) -> list[str]:
    """A modes value as mode names: a list, a JSON list or string, or plain
    text (commas separate, so a bare string is one mode). A number or a
    mapping is no mode (review N4; v2's helper keeps its own behaviour)."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            pass
        if isinstance(value, str):
            value = value.split(",")
    if not isinstance(value, (list, tuple)):
        return []
    return [m.strip() for m in value if isinstance(m, str) and m.strip()]


def _modes(req: dict) -> list[str]:
    return _mode_list(req.get("modes"))


#: Caps on what one request row can add to the fixed text (review N1: a
#: 200-file request gave 1,596 words). The row itself keeps everything.
MAX_FILES, MAX_PAGES, MAX_MODES = 4, 2, 4


def _clip(value, words: int, chars: int = 120) -> str:
    """A request string as the text shows it: at most ``words`` words and
    ``chars`` characters."""
    s = " ".join(str(value or "").split()[:words])
    return s if len(s) <= chars else s[:chars].rstrip() + "…"


def _first(items: list, n: int) -> list:
    return items[:n] + ([f"and {len(items) - n} more"] if len(items) > n else [])


def _target_text(req: dict, db=None) -> str:
    """The Module line: an existing Module by id and label; a new one by the
    mode it serves — and when a DRAFT Module for that mode exists by now, that
    draft (a second one is refused: use it). okuro's own label is never cut
    to its first words (it read "(new Module suggestion:)" for 597 of 1,389
    discovered models). Discovery's target is a hint; the research decides."""
    target_kind = str(req.get("target_kind") or "").strip()
    module = _clip(req.get("target_module"), 1, 60)
    label = _clip(req.get("target_label"), 8, 80)
    if target_kind != "new":
        return f"{module} ({label})" if module and label else module or "your research decides"
    what = label.split(":", 1)[1].strip() if ":" in label else ""
    mode = module
    drafts: list = []
    if mode:
        try:
            from okuro.ai_models.recipes import DRAFT, covering_modules

            drafts = covering_modules(mode, db=db, status=DRAFT)
        except Exception:  # noqa: BLE001 — no store: the new-Module line
            drafts = []
    if drafts:
        return (f"the draft Module {drafts[0]} for {mode}{f' ({what})' if what else ''} — use "
                "it; it goes live with the verdict")
    if mode:
        return f"a new Module for {mode}{f' ({what})' if what else ''}, a draft until the verdict"
    return "a new Module for the mode your research finds, a draft until the verdict"


def request_facts(req: dict, db=None) -> dict[str, str]:
    """The request row's facts as the v3 text shows them, each field capped
    (:data:`MAX_FILES` …, :func:`_clip`). The Try estimate is shown, never a
    ceiling (owner D1 = A)."""
    modes = [_clip(m, 1, 40) for m in _modes(req)]
    target = _target_text(req, db)
    budget = _loads(req.get("budget"), {}) or {}
    parts = [f"download {_gb(budget['download_gb'])}" if isinstance(budget, dict)
             and budget.get("download_gb") else "",
             f"disk {_gb(budget['disk_gb'])}" if isinstance(budget, dict)
             and budget.get("disk_gb") else ""]
    quality = _loads(req.get("quality"), None)
    files = [f for f in ((quality or {}).get("files") or []) if isinstance(f, dict)] \
        if isinstance(quality, dict) else []
    shown = [f"{_clip(f.get('path'), 1, 120)} ({_gb(f.get('size_gb'))}"
             + (f", {_clip(f.get('part'), 2, 40)} from {_clip(f.get('catalog_id'), 1, 120)}"
                if f.get("part") else "") + ")" for f in files]
    licence = _loads(req.get("licence"), {}) or {}
    urls = [str(ln.get("url") or "").strip() for ln in
            ((licence.get("links") if isinstance(licence, dict) else None) or [])
            if isinstance(ln, dict)]
    urls = list(dict.fromkeys(_clip(u, 1, 200) for u in urls if u.startswith("https://")))
    return {
        "request_id": _clip(req.get("id"), 1, 80),
        "catalog_id": _clip(req.get("catalog_id"), 1, 160),
        "display_name": _clip(req.get("display_name") or req.get("catalog_id"), 4, 80),
        "pages": f"; pages: {', '.join(_first(urls, MAX_PAGES))}" if urls else "",
        "modes": ", ".join(_first(modes, MAX_MODES)) or "none named",
        "target": target,
        "files": ", ".join(_first(shown, MAX_FILES)) or "none named; you pick the files that fit",
        "estimate": ", ".join(p for p in parts if p) or "none",
    }


# --- the worked examples: the user's own Recipes -------------------------------

def example_recipes(req: Optional[dict] = None, *, db=None,
                    limit: int = EXAMPLE_LIMIT) -> list[dict]:
    """Up to ``limit`` of this install's tested or live Recipes, one version
    per Recipe (live before tested, then the newest), read from the Recipe
    store. Ranked by the request (its Module first, then a shared mode), then
    a Recipe that translates (the owner's intent: words never reach a model as
    written), then live. A Recipe on a runner okuro no longer has is not an
    example to follow."""
    from okuro.ai_models import recipes as R

    best: dict[str, dict] = {}
    for status in (R.LIVE, R.TESTED):
        for rec in R.list_recipes(status=status, db=db):
            if R.is_removed_runner(rec.get("runner")):
                continue
            have = best.get(rec["id"])
            if have is None or (have["status"] != R.LIVE and rec["version"] > have["version"]):
                best[rec["id"]] = rec
    req = req or {}
    module = str(req.get("target_module") or "")
    modes = set(_modes(req))

    def rank(rec: dict) -> tuple:
        translates = bool(((rec.get("prompt") or {}).get("rewrite") or {}).get("llm"))
        return (rec.get("module") != module, not (modes & set(_mode_list(rec.get("modes")))),
                not translates, rec["status"] != R.LIVE, rec["id"])

    return sorted(best.values(), key=rank)[:max(0, int(limit))]


#: The ALLOW-LIST a worked example is built from (WP A3, lead + watcher
#: 2026-10-23): Recipe field -> what of it an example shows. Nothing else of
#: a Recipe row is read for the text: runtime_pin (doors, homes, GPUs),
#: components, sources, measured, lineage, harvest, runtime, requests,
#: golden, the created_* columns, and any field a later migration adds, stay
#: out by default. "plain" = okuro's own summary: numbers, booleans and
#: values from okuro's closed lists only, host-free by construction. "quoted"
#: = this install's own text, shown only on "> " lines after the place
#: filter (:func:`_prose`). "omitted" = never shown.
EXAMPLE_FIELDS: dict[str, str] = {
    "module": "quoted: the Module id",
    "model_ref": "quoted: the model's name on this install",
    "version": "quoted with the name (a number)",
    "status": "plain: one of the store's statuses",
    "runner": "plain: one of the store's runners",
    "modes": "plain: the modes of okuro's mode registry; quoted: any other mode name",
    "graph": "plain: the node count; quoted: the node classes, at most 8 (inputs, titles, "
             "values omitted)",
    "graphs": "per mode, as graph; its input map as input_map",
    "input_map": "plain: slots bound by marker and by node id; quoted: the marker names, "
                 "at most 8",
    "settings": "plain: which qualities; quoted: name=value of plain values (nested omitted)",
    "size_rule": "plain: whether it differs per quality; quoted: name=value of plain values",
    "prompt": "plain: translator on/off, rule and worked-example counts; quoted: the first "
              "200 characters of rewrite.system (rules and examples themselves omitted)",
    "weaknesses": "quoted: the first two texts, 120 characters each (evidence omitted)",
    "levers": "plain: count and kinds; quoted: labels (says, targets, values omitted)",
    "driver": "plain: present or not, its hooks, whether it makes the words (source omitted)",
}

#: A word of free text that points at a place: a path in any OS's form, a
#: home, an environment variable, a user or host address, an IPv4 or IPv6
#: address (bare or bracketed, with a zone), a port. Generic: it names no
#: host. A word with two or more colons between hex digits counts as IPv6.
_PLACE = re.compile(r"[/\\~@]|%[A-Za-z_][A-Za-z0-9_]*%|\$\{?[A-Za-z_]|"
                    r"\d+\.\d+\.\d+\.\d+|:\d{2,5}\b|^[A-Za-z]:|"
                    r"(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}")


def _prose(text, n: int) -> str:
    """This install's own text as an example quotes it: Unicode folded to
    its plain form (NFKC), whitespace folded, every word that points at a
    place dropped (:data:`_PLACE`), cut at ``n`` characters."""
    folded = unicodedata.normalize("NFKC", str(text or ""))
    s = " ".join(w for w in folded.split() if not _PLACE.search(w))
    return s if len(s) <= n else s[:n].rstrip() + " …"


def _quoted_value(v) -> Optional[str]:
    """A setting value on a quoted line: a number, a boolean, or short text
    through :func:`_prose`. Lists and nested values are omitted."""
    if isinstance(v, bool):
        return json.dumps(v)
    if isinstance(v, (int, float)) and v == v and abs(v) != float("inf"):
        return json.dumps(v)
    if isinstance(v, str):
        return _prose(v, 40) or None
    return None


def _pairs(d, limit: int = 8) -> list[str]:
    out = []
    for k, v in (d.items() if isinstance(d, dict) else ()):
        key, shown = _prose(k, 40), _quoted_value(v)
        if key and " " not in key and shown is not None:
            out.append(f"{key}={shown}")
    return out[:limit]


def _count(graph) -> int:
    return len(graph) if isinstance(graph, dict) else 0


def _classes(graph) -> str:
    if not isinstance(graph, dict) or not graph:
        return ""
    found = Counter(_prose(n.get("class_type"), 60) for n in graph.values() if isinstance(n, dict))
    named = [(c, k) for c, k in found.most_common() if c and " " not in c]
    shown = ", ".join(c if k == 1 else f"{c} x{k}" for c, k in named[:8])
    return shown + (" …" if len(named) > 8 else "")


def _bindings(maps: list) -> tuple[list[str], int, int]:
    """(marker names, slots bound by marker, slots bound by node id)."""
    markers: set[str] = set()
    by_marker = by_id = 0
    for imap in maps:
        for slot, target in (imap.items() if isinstance(imap, dict) else ()):
            targets = target if (isinstance(target, list) and target
                                 and isinstance(target[0], (list, dict))) else [target]
            for t in targets:
                if isinstance(t, dict):
                    by_marker += 1
                    name = _prose(t.get("marker") or slot, 40)
                    if name and " " not in name:
                        markers.add(name)
                else:
                    by_id += 1
    return sorted(markers), by_marker, by_id


def portable_view(rec: dict) -> dict:
    """What a worked example may say about one Recipe row, split in two:
    ``plain`` (okuro's own summary: numbers, booleans, okuro's closed lists)
    and ``quoted`` (this install's own text after the place filter). The
    :data:`EXAMPLE_FIELDS` of the row are its ONLY read; :func:`render_example`
    reads nothing else."""
    from okuro.ai_models import recipes as R
    from okuro.ai_models.levers.validate import LEVER_KINDS
    from okuro.ai_models.modes import MODES
    from okuro.inference.recipe_driver import HOOKS

    row = {k: rec.get(k) for k in EXAMPLE_FIELDS}
    modes = _mode_list(row["modes"])
    graphs = row["graphs"] if isinstance(row["graphs"], dict) else {}
    per_mode = {m: g for m, g in graphs.items() if isinstance(g, dict)}
    if per_mode:
        nodes = sum(_count(g.get("graph")) for g in per_mode.values())
        classes = [f"{_prose(m, 40) or '?'}: {_classes(g.get('graph')) or 'none'}"
                   for m, g in per_mode.items()]
        maps = [g.get("input_map") for g in per_mode.values()]
    else:
        nodes, classes = _count(row["graph"]), [_classes(row["graph"])]
        maps = [row["input_map"]]
    markers, by_marker, by_id = _bindings(maps)
    settings = row["settings"] if isinstance(row["settings"], dict) else {}
    size = row["size_rule"] if isinstance(row["size_rule"], dict) else {}
    prompt = row["prompt"] if isinstance(row["prompt"], dict) else {}
    rewrite = prompt.get("rewrite") if isinstance(prompt.get("rewrite"), dict) else {}
    driver = row["driver"] if isinstance(row["driver"], dict) else {}
    weak = [w.get("text") if isinstance(w, dict) else w
            for w in (row["weaknesses"] if isinstance(row["weaknesses"], list) else [])]
    levers = [lv for lv in (row["levers"] if isinstance(row["levers"], list) else [])
              if isinstance(lv, dict)]
    version = row["version"] if isinstance(row["version"], int) else None
    plain = {
        "status": row["status"] if row["status"] in R.STATUSES else None,
        "modes": [m for m in modes if m in MODES],
        "runner": row["runner"] if row["runner"] in R.RUNNERS else None,
        "nodes": nodes, "by_marker": by_marker, "by_id": by_id,
        "qualities": [q for q in R.QUALITIES if q in settings],
        "size_per_quality": bool(size.get("by_quality")),
        "translator": rewrite.get("llm") is True,
        "rules": len(prompt["rules"]) if isinstance(prompt.get("rules"), list) else 0,
        "worked": len(prompt["examples"]) if isinstance(prompt.get("examples"), list) else 0,
        "levers": len(levers),
        "lever_kinds": sorted({lv["kind"] for lv in levers if lv.get("kind") in LEVER_KINDS}),
        "driver": bool(driver.get("sha256") or driver.get("source")),
        "hooks": [h for h in (driver.get("hooks") or []) if h in HOOKS],
        "makes_words": driver.get("handles_prompt") is True,
        "version": version,
    }
    quoted = {
        "recipe": f"{_prose(row['module'], 60) or '?'}/{_prose(row['model_ref'], 120) or '?'}"
                  + (f" v{version}" if version is not None else ""),
        "modes": [p for p in (_prose(m, 40) for m in modes if m not in MODES) if p],
        "classes": [c for c in classes if c],
        "markers": _first([f"in:{m}" for m in markers], 8),
        "settings": {q: _pairs(settings.get(q)) for q in plain["qualities"]},
        "size_rule": _pairs({k: v for k, v in size.items() if k != "by_quality"}),
        "instruction": _prose(rewrite.get("system"), 200) if plain["translator"] else "",
        "weaknesses": [p for p in (_prose(w, 120) for w in weak[:2]) if p],
        "levers": [p for p in (_prose(lv.get("label"), 40) for lv in levers[:7]) if p],
    }
    return {"plain": plain, "quoted": quoted}


#: How an example's quoted lines start: everything after it is this
#: install's own text.
QUOTE = "  > "


def render_example(rec: dict, n: int, *, db=None) -> str:
    """Worked example ``n`` from one Recipe: ONE plain line built only from
    :func:`portable_view`'s ``plain`` part (and the version's test-run counts
    from the store), then :data:`QUOTE` lines with its ``quoted`` part."""
    from okuro.ai_models import recipes as R

    v = portable_view(rec)
    p, q = v["plain"], v["quoted"]
    runs = R.test_runs(rec["id"], p["version"], db=db) if p["version"] is not None else []
    passed = sum(1 for r in runs if R.passing(r))
    bits = [p["status"] or "a version", *([f"runner {p['runner']}"] if p["runner"] else []),
            *([f"modes {', '.join(p['modes'])}"] if p["modes"] else []),
            f"{p['nodes']} graph nodes",
            f"{p['by_marker']} inputs by marker and {p['by_id']} by node id"]
    bits.append(f"translator on ({p['rules']} rules, {p['worked']} worked examples)"
                if p["translator"] else "translator off")
    bits.append("driver " + (", ".join(p["hooks"] or ["pre"])
                             + (" (makes the words itself)" if p["makes_words"] else ""))
                if p["driver"] else "no driver")
    bits.append(f"settings for {' and '.join(p['qualities'])}" if p["qualities"] else "no settings")
    if p["size_per_quality"]:
        bits.append("size rule per quality")
    if p["levers"]:
        kinds = f" ({', '.join(p['lever_kinds'])})" if p["lever_kinds"] else ""
        bits.append(f"{p['levers']} levers{kinds}")
    bits.append(f"{len(runs)} test runs, {passed} passing")
    lines = [f"- Example {n}: " + ", ".join(bits)]
    quoted = [f"recipe: {q['recipe']}"]
    if q["modes"]:
        quoted.append("modes: " + ", ".join(q["modes"]))
    quoted += [f"graph: {c}" for c in q["classes"]]
    if q["markers"]:
        quoted.append("markers: " + ", ".join(q["markers"]))
    for qual, pairs in q["settings"].items():
        quoted.append(f"settings {qual}: {', '.join(pairs) or 'none'}")
    if q["size_rule"]:
        quoted.append("size rule: " + ", ".join(q["size_rule"]))
    if q["instruction"]:
        quoted.append(f"translator instruction starts: \"{q['instruction']}\"")
    if q["weaknesses"]:
        quoted.append("weaknesses: " + "; ".join(f"\"{w}\"" for w in q["weaknesses"]))
    if q["levers"]:
        quoted.append("levers: " + ", ".join(q["levers"]))
    lines += [QUOTE + line for line in quoted]
    return "\n".join(lines)


def examples_text(req: Optional[dict] = None, *, db=None) -> str:
    """The examples block: the user's Recipes, or the one-sentence notice."""
    recs = example_recipes(req, db=db)
    if not recs:
        return NO_EXAMPLES
    head = ("This install's own Recipes, closest to this request first: how a Recipe here "
            "looks, not how this model runs. Each plain line is okuro's summary; the lines "
            "starting with > quote this install's own data, with paths, addresses and ports "
            "left out.")
    return head + "\n\n" + "\n".join(render_example(r, i, db=db)
                                       for i, r in enumerate(recs, 1))


# --- the instruction --------------------------------------------------------------

def build_instruction(req: dict, *, db=None) -> str:
    """The v3 loop agent's instruction for request row ``req``. ``db`` is
    the okuro database whose Recipe store the examples come from (default:
    this install's)."""
    from okuro.ai_models.recipes import DATA_RUNNERS, QUALITIES

    facts = request_facts(req, db)
    fill = {
        **facts,
        "quotes": "\n".join(f"> \"{q}\"" for q in INTENT_QUOTES),
        "decisions": "\n".join(f"- {d}" for d in INTENT_DECISIONS),
        "data_runners": ", ".join(f"`{r}`" for r in DATA_RUNNERS),
        "qualities": ", ".join(f"`{q}`" for q in QUALITIES),
        "examples": examples_text(req, db=db),
    }
    head = f"Onboard {facts['display_name']} (request {facts['request_id']})"
    body = [f"## {i}. {title}\n\n{text.format(**fill)}"
            for i, (title, text) in enumerate(SECTIONS, 1)]
    return head + "\n\n" + "\n\n".join(body) + "\n"


# --- a kind okuro serves itself (the served workflow) ----------------------------

#: The served run's sections (workflow_defs/model-onboarding-served.yaml): the
#: same intent and tools, okuro's own activation as the test, no Recipe and no
#: verdict card (owner c3724cfd, 2026-10-15: "text/code/vision models: research
#: -> download -> automatic activation under okuro's GPU broker -> served by
#: okuro's gateway (no Recipe)").
SERVED_SECTIONS: tuple[tuple[str, str], ...] = (
    SECTIONS[0],
    ("The job",
     "You are this run's one agent, taking a model okuro serves itself — a kind of "
     "{served_caps} — to an activated model on this machine (the fit step's reading is "
     "advice, not a verdict): research what it is and how it is prompted (its chat "
     "template, context, the formats and quantisations its makers publish), pull the "
     "file(s) okuro's own engines run ({text_engines} for text and vision; which format "
     "an engine runs is in cortex: inference/activation), and hand them over. okuro "
     "activates each under its GPU broker and proves it serves; that ends the run.\n\n"
     "This run:\n"
     "- request {request_id}: {display_name} ({catalog_id}){pages}\n"
     "- modes discovery saw (a hint): {modes}\n"
     "- files chosen on Try: {files}\n"
     "- estimate shown at Try: {estimate}"),
    ("okuro's tools",
     "- Infrastructure: `infra_map`, `infra_snapshot`, `infra_provides`. Read it first.\n"
     "- Knowledge: `read_memory`, `cortex_search`, `web_search`, `web_fetch`; findings "
     "go in a report (`artifact_write`) with sources and dates.\n"
     "- Downloads: `model_pull` into okuro's model store (it makes the bundle and queues "
     "its activation); `model_fit` and `sysinfo_storage_status` say what fits.\n"
     "- Activation now: `okuro models activate <bundle id>` instead of waiting for the "
     "daemon; the stamp on the bundle says what it proved or why it failed.\n"
     "- Platform gap: what okuro itself lacks goes in `platform_requests` of your hand-over "
     "(`write_role_handover`); carry on without it where you can."),
    ("What reaches the owner",
     "Three moments here, nothing else:\n"
     "1. Try: licence, quality, what gets downloaded (behind you).\n"
     "2. An honest exit, when okuro cannot activate it: okuro's own reason.\n"
     "3. A drift alert, later, only on a visible change.\n\n"
     "Activation is the owner's standing decision: no Recipe, no Module, no question. "
     "The rest is your call."),
    SECTIONS[-1],
)


def build_served_instruction(req: dict, *, db=None, served=None, engines=None) -> str:
    """The served run's agent instruction for request row ``req``: the kinds
    okuro serves and the engines that serve them are read live
    (qualifiers.served_capabilities, activation's engines), never kept here."""
    if served is None:
        from okuro.inference.qualifiers import served_capabilities

        served = served_capabilities()
    if engines is None:
        from okuro.inference.activation import _TEXT_ENGINES

        engines = _TEXT_ENGINES
    facts = request_facts(req, db)
    fill = {
        **facts,
        "quotes": "\n".join(f"> \"{q}\"" for q in INTENT_QUOTES),
        "decisions": "\n".join(f"- {d}" for d in INTENT_DECISIONS),
        "served_caps": ", ".join(f"`{c}`" for c in served) or "none registered",
        "text_engines": ", ".join(engines) or "none",
    }
    head = f"Onboard {facts['display_name']} (request {facts['request_id']})"
    body = [f"## {i}. {title}\n\n{text.format(**fill)}"
            for i, (title, text) in enumerate(SERVED_SECTIONS, 1)]
    return head + "\n\n" + "\n\n".join(body) + "\n"


__all__ = ["INTENT_QUOTES", "INTENT_DECISIONS", "TOOL_NAMES", "JOB_KINDS", "CLI_COMMANDS",
           "HANDOVER_FIELDS", "EXAMPLES_TITLE", "NO_EXAMPLES", "EXAMPLE_LIMIT", "SECTIONS",
           "EXAMPLE_FIELDS", "QUOTE", "MAX_FILES", "MAX_PAGES", "MAX_MODES", "request_facts",
           "example_recipes", "portable_view",
           "render_example", "examples_text",
           "build_instruction", "SERVED_SECTIONS", "build_served_instruction"]
