# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Run folders for prism motion decks — open a run from a brief (what the deck
#   should carry; prism researches it) or a source (okuro artifact or file) and its
#   readers (okuro-people, optionally through a channel), and the per-reader paths the
#   method, build, check, fact check and results page share; the phase of a run in progress.
# index: ROOT | Run | open_run | load_run | set_task | method_for | rulings | phase_of | list_runs | import_decks
# AGENT_HEADER_END -->
"""A prism motion-deck run on disk::

    <okuro home>/prism-stage/<run_id>/
      run.json               brief or source, readers (+ person, channel, brand), kit, task, created
      brief.txt              what the owner wants the decks to carry (a run opened from a brief)
      source.txt             the source text: the artifact body or file copy, or — for a brief —
                             the research dossier the agent writes in step 0
      purpose.txt            optional: what the decks are for, who presents, the situation, the language
      facts.txt              written by the agent: numbered facts + CORE line
      <reader>/recipient.txt from okuro-people, with the channel the deck is sent through
      <reader>/brand.txt     the reader's brand and its rules; <reader>/kit/ the kit generated from it
      <reader>/show.js, meta.json, ledger.txt     the reader's beat sheet and reasoning
      <reader>/deck/         authored scenes; build writes index.html, check writes check/
      <reader>/factcheck.json  merged flags of every round + the rulings
      index.html             the results page

The run id hashes brief, source, readers and kit, so opening the same run twice resumes it.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path

from okuro.db.engine import okuro_home


def _root() -> Path:
    return okuro_home() / "prism-stage"


def slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return s[:40] or "reader"


@dataclass
class Run:
    run_id: str
    dir: Path
    readers: list[str]          # reader folder names
    kit: str                    # design kit folder ("" = okuro's neutral kit)
    scope: str = "deck"         # "beats": the run ends with the beat sheet

    def reader_dir(self, reader: str) -> Path:
        if reader not in self.readers:
            raise ValueError(f"run {self.run_id} has no reader {reader!r} (readers: {self.readers})")
        return self.dir / reader

    def kit_for(self, reader: str) -> str:
        """The run's kit when one was given; else the kit generated from the reader's brand; else ""."""
        if self.kit:
            return self.kit
        own = self.reader_dir(reader) / "kit"
        return str(own) if (own / "tokens.css").is_file() else ""


def _source_text(artifact_id: str, source_path: str) -> tuple[str, str]:
    if artifact_id:
        from okuro.sense.artifacts import artifact_get
        a = artifact_get(artifact_id)
        if not a or not a.get("body"):
            raise ValueError(f"artifact {artifact_id} not found or empty")
        return f"{a.get('title', '')}\n\n{a['body']}", f"artifact:{artifact_id}"
    p = Path(source_path).expanduser()
    if not p.is_file():
        raise ValueError(f"source file {p} not found")
    return p.read_text(), f"file:{p.resolve()}"


SCOPES = ("deck", "beats")


def open_run(*, artifact_id: str = "", source_path: str = "", brief: str = "", readers: list | None = None,
             recipients: list | None = None, kit: str = "", purpose: str = "", facts_path: str = "",
             scope: str = "deck", replica: int = 0, label: str = "") -> Run:
    """Create (or resume) the run for this brief or source, these readers, this kit and this purpose.

    ``brief`` alone is enough: the agent researches the topic and writes source.txt itself.
    ``recipients`` are people-picker objects ``{person_id, channel_id?}``; ``readers`` plain ids or names.

    For a measured experiment: ``facts_path`` fixes the numbered facts (facts.txt, never renumbered, so
    every run cites the same F-numbers); ``scope="beats"`` stops after the beat sheet (structure lives
    there); ``replica`` makes an otherwise identical run a separate rerun (the noise floor).
    """
    if scope not in SCOPES:
        raise ValueError(f"scope is one of {SCOPES}")
    from okuro.prism.stage.readers import Recipient, normalize, resolve_person, write_reader

    brief = (brief or "").strip()
    if not (artifact_id or source_path or brief):
        raise ValueError("say what the deck should carry (brief), or give a source: artifact_id or source_path")
    wanted = normalize(readers, recipients)
    if not wanted:
        raise ValueError("at least one reader is required")
    people = []
    for r in wanted:
        pid, name = resolve_person(r.person_id)
        people.append((Recipient(pid, r.channel_id), name))
    key = {"a": artifact_id, "f": source_path, "b": brief,
           "r": sorted(f"{r.person_id}|{r.channel_id}" for r, _ in people), "k": kit, "p": purpose.strip()}
    if facts_path or scope != "deck" or replica:      # only experiment runs carry these, so older run ids hold
        key.update(facts=facts_path, scope=scope, replica=int(replica))
    key = json.dumps(key, sort_keys=True)
    run_id = hashlib.sha256(key.encode()).hexdigest()[:12]
    d = _root() / run_id
    folders: list[str] = []
    for _, name in people:
        f = slug(name)
        while f in folders:
            f += "-2"
        folders.append(f)
    if not (d / "run.json").exists():
        text, origin = _source_text(artifact_id, source_path) if (artifact_id or source_path) else ("", "research")
        d.mkdir(parents=True, exist_ok=True)
        if text:
            (d / "source.txt").write_text(text)
        if brief:
            (d / "brief.txt").write_text(brief + "\n")
        if purpose.strip():
            (d / "purpose.txt").write_text(purpose.strip() + "\n")
        if facts_path:
            fp = Path(facts_path).expanduser()
            if not fp.is_file():
                raise ValueError(f"facts file {fp} not found")
            (d / "facts.txt").write_text(fp.read_text())
        entries = {f: {"name": name, **write_reader(d / f, r, run_kit=kit)} for (r, name), f in zip(people, folders)}
        (d / "run.json").write_text(json.dumps({
            "run_id": run_id, "source": origin, "brief": brief, "readers": {f: e["name"] for f, e in entries.items()},
            "recipients": entries, "kit": kit, "scope": scope, "replica": int(replica), "label": label,
            "facts_fixed": bool(facts_path), "created": time.strftime("%Y-%m-%dT%H:%M:%S")},
            indent=1, ensure_ascii=False))
    return load_run(run_id)


def set_task(run: Run, task_id: str, url: str = "") -> None:
    """Record the orchestrator task that builds this run, so the prism page can follow it."""
    f = run.dir / "run.json"
    m = json.loads(f.read_text())
    m.update(task_id=task_id, task_url=url, launched=time.strftime("%Y-%m-%dT%H:%M:%S"))
    f.write_text(json.dumps(m, indent=1, ensure_ascii=False))


def load_run(run_id: str) -> Run:
    d = _root() / run_id
    if not (d / "run.json").exists():
        raise ValueError(f"no prism stage run {run_id!r} — open it with prism_stage_open")
    m = json.loads((d / "run.json").read_text())
    return Run(run_id=run_id, dir=d, readers=list(m["readers"]), kit=m.get("kit", ""), scope=m.get("scope", "deck"))


def method_for(run: Run) -> str:
    from okuro.prism.stage.method import BEATS_ONLY, METHOD
    text = METHOD.replace("{run}", str(run.dir)).replace("{readers}", ", ".join(run.readers))
    if run.scope == "beats":
        text = text[:text.index("4 · AUTHOR THE SCENES")] + BEATS_ONLY
    if (run.dir / "facts.txt").exists() and not (run.dir / "brief.txt").exists():
        text = text.replace("RUN FOLDER:", BLIND + "\n\nRUN FOLDER:", 1)
    return text


# A measured run is blind: an author that has seen how it is scored is no longer showing what the
# reader does to the deck (found 2026-11-08: a run of the two-reader proof opened the measurement code).
BLIND = """MEASURED RUN — BLIND. This run is one of many rebuilt from the same facts and measured afterwards.
- Read ONLY the run folder and what the prism_stage tools return. Do not open okuro's source code, any
  repository, any other run folder, or any experiment, measurement or results file. Do not search memory,
  artifacts or code (no read_memory, artifact_search, cortex). The one exception: the translation research,
  by its id only — artifact_get('ac79d583-fb8f-428f-bcab-ba5afc9fdb38').
- facts.txt IS GIVEN: use it exactly as it stands — never renumber, reword or extend it; every run cites the
  same F-numbers. purpose.txt is given too: take it as it stands.
- Every file you open is logged and checked afterwards; a run that looked outside is discarded."""


def factcheck_file(run: Run, reader: str) -> Path:
    return run.reader_dir(reader) / "factcheck.json"


def rulings(run: Run, reader: str) -> dict:
    f = factcheck_file(run, reader)
    return json.loads(f.read_text()) if f.exists() else {"rounds": [], "rulings": []}


# ---------------------------------------------------------------------------
# listing and import — what the prism page shows


# What the agent has written so far, newest step first: the phase a run in progress is in.
PHASES = (
    ("done", "results page written"), ("rulings", "ruling on fact-check flags"), ("factcheck", "fact check"),
    ("check", "render check"), ("scenes", "authoring the scenes"), ("beats", "writing the beat sheet"),
    ("reader", "reading the reader"), ("facts", "numbering the facts"), ("research", "researching the topic"),
)


def phase_of(run: Run, reader: str) -> str:
    rdir, d = run.dir / reader, run.dir
    if (d / "index.html").exists():
        return "done"
    if rulings(run, reader)["rulings"]:
        return "rulings"
    if rulings(run, reader)["rounds"]:
        return "factcheck"
    if (rdir / "deck" / "index.html").exists():
        return "check"
    if (rdir / "show.js").exists():
        return "scenes"
    if (rdir / "ledger.txt").exists():
        return "beats"
    if (d / "facts.txt").exists():
        return "reader"
    if (d / "source.txt").exists():
        return "facts"
    return "research"


def _task_state(task_id: str) -> dict:
    """The orchestrator task's status and page, or {} when it cannot be read."""
    if not task_id:
        return {}
    try:
        from okuro.orchestrator.api.state_reader import read_task_summary
        from okuro.orchestrator.config import load_config
        from okuro.orchestrator.workflow_start import TASK_LINK
        s = read_task_summary(load_config().tasks_dir / task_id)
        return {"task_id": task_id, "status": s.status if s else "unknown", "url": TASK_LINK.format(task_id=task_id)}
    except Exception:  # noqa: BLE001 — a listing never fails on one unreadable task
        return {"task_id": task_id, "status": "unknown"}


def _deck_summary(run: Run, reader: str, names: dict) -> dict:
    rdir = run.dir / reader
    deck = rdir / "deck"
    meta = json.loads((rdir / "meta.json").read_text()) if (rdir / "meta.json").exists() else {}
    res = deck / "check" / "results.json"
    summary = json.loads(res.read_text()).get("summary") if res.exists() else None
    state = rulings(run, reader)
    show = rdir / "show.js"
    scenes = len(re.findall(r"^\s*\{ id: '", show.read_text(), re.M)) if show.exists() else None
    from okuro.stage.checker import passed
    name = names.get(reader, reader)
    rec = rdir / "recipient.txt"
    if rec.exists() and " " not in name:   # opened with a person id: show the person's display name
        m = re.search(r"^# (.+)$", rec.read_text(), re.M)
        name = m.group(1).strip() if m else name
    return {
        "reader": reader, "reader_name": name, "title": meta.get("title") or reader,
        "lang": meta.get("lang", ""), "built": (deck / "index.html").exists(),
        "scenes": scenes, "clicks": (summary or {}).get("beats"),
        "gates_passed": passed(summary) if summary else None,
        "factcheck_rounds": len(state["rounds"]),
        "open_flags": len([r for r in state["rulings"] if isinstance(r, dict) and r.get("status") == "open"]),
        "has_sheet": (deck / "check" / "rest-sheet.png").exists(),
        "updated": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime((deck / "index.html").stat().st_mtime))
        if (deck / "index.html").exists() else None,
        "phase": phase_of(run, reader),
    }


def list_runs() -> list[dict]:
    """Every run with a built deck, and every launched run still being made, newest first.

    A run in progress lists ALL its readers (``built`` false until the deck exists) with the phase
    it is in and its task's status; a run opened but never launched stays hidden until it has a deck."""
    out = []
    root = _root()
    for f in root.glob("*/run.json") if root.exists() else []:
        m = json.loads(f.read_text())
        run = load_run(m["run_id"])
        decks = [_deck_summary(run, r, m["readers"]) for r in run.readers]
        task = _task_state(m.get("task_id", ""))
        if not task:
            decks = [d for d in decks if d["built"]]
        if decks:
            out.append({"run_id": run.run_id, "source": m.get("source", ""), "created": m.get("created", ""),
                        "label": m.get("label", ""), "imported": bool(m.get("imported")), "kit": m.get("kit", ""),
                        "brief": m.get("brief", ""), "task": task or None,
                        "decks": decks})
    return sorted(out, key=lambda r: max([d["updated"] or "" for d in r["decks"]] + [r["created"]]), reverse=True)


def import_decks(decks: list[dict], *, label: str, source: str) -> Run:
    """Register decks built outside a run (each ``{"dir": <deck folder with index.html>, "reader": <name>,
    "input": <folder with show.js/meta.json/ledger.txt, optional>}``) as one run, so the prism page lists
    them. Files are COPIED; the originals stay where they are."""
    import shutil

    if not decks:
        raise ValueError("nothing to import")
    key = json.dumps({"import": label, "dirs": [str(Path(d["dir"]).resolve()) for d in decks]}, sort_keys=True)
    run_id = "imp-" + hashlib.sha256(key.encode()).hexdigest()[:8]
    d = _root() / run_id
    readers, folders = {}, []
    for item in decks:
        src = Path(item["dir"]).expanduser().resolve()
        if not (src / "index.html").is_file():
            raise ValueError(f"{src} has no built index.html")
        f = slug(item["reader"])
        while f in folders:
            f += "-2"
        folders.append(f)
        readers[f] = item["reader"]
        deck = d / f / "deck"
        (deck / "check").mkdir(parents=True, exist_ok=True)
        shutil.copy2(src / "index.html", deck / "index.html")
        for name in ("results.json", "rest-sheet.png", "motion-sheet.png"):
            if (src / "check" / name).is_file():
                shutil.copy2(src / "check" / name, deck / "check" / name)
        inp = Path(item["input"]).expanduser().resolve() if item.get("input") else None
        for name in ("show.js", "meta.json", "ledger.txt"):
            if inp and (inp / name).is_file():
                shutil.copy2(inp / name, d / f / name)
        if item.get("title") and not (d / f / "meta.json").exists():
            (d / f / "meta.json").write_text(json.dumps({"title": item["title"]}))
    (d / "run.json").write_text(json.dumps({"run_id": run_id, "source": source, "label": label, "readers": readers,
                                            "kit": "", "imported": True,
                                            "created": time.strftime("%Y-%m-%dT%H:%M:%S")}, indent=1))
    return load_run(run_id)
