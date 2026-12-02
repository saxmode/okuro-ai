# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The run's results page — one entry per reader with gates, fact-check flags and
#   rulings, the reader model from the ledger, contact sheets and the deck link.
# index: write_page
# AGENT_HEADER_END -->
"""Results page for a prism motion-deck run."""

from __future__ import annotations

import json
from pathlib import Path

from okuro.prism.stage.runs import Run, rulings
from okuro.stage.page import DeckEntry, results_page


def write_page(run: Run) -> Path:
    meta = json.loads((run.dir / "run.json").read_text())
    entries = []
    for reader in run.readers:
        rdir = run.reader_dir(reader)
        if not (rdir / "deck" / "check" / "results.json").exists():
            continue
        title = json.loads((rdir / "meta.json").read_text()).get("title", reader) if (rdir / "meta.json").exists() else reader
        ledger = (rdir / "ledger.txt").read_text() if (rdir / "ledger.txt").exists() else ""
        state = rulings(run, reader)
        last = state["rounds"][-1] if state["rounds"] else {}
        entries.append(DeckEntry(title=title, reader=meta["readers"].get(reader, reader), deck_dir=rdir / "deck",
                                 reader_model=ledger.split("FACT LEDGER")[0].strip(),
                                 factcheck={"core_missing": last.get("core_missing", []), "rulings": state["rulings"]}))
    if not entries:
        raise ValueError("no reader has a checked deck yet — run prism_stage_check first")
    rounds = {r: len(rulings(run, r)["rounds"]) for r in run.readers}
    return results_page(
        entries, run.dir / "index.html", heading="Motion decks: results",
        intro=(f"Source: {meta['source']}. One agent wrote each reader's beat sheet and scenes; a model from another "
               f"family checked the facts ({', '.join(f'{k}: {v} round(s)' for k, v in rounds.items())}). A flag count "
               "of zero rests on those runs only: one run of the checker is a sample, not proof."),
        questions=[f"Would you present the deck to {meta['readers'].get(e.deck_dir.parent.name, e.reader)}? yes / no"
                   for e in entries])
