# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The results page for one or more stage decks — gates, fact-check flags with
#   their rulings, the reader model, contact sheets and a link to each live deck, as
#   ONE self-contained black-on-white HTML file the owner opens with file://.
# index: DeckEntry | results_page | _gate_rows | _jpeg
# AGENT_HEADER_END -->
"""Results page for stage decks: what the owner looks at before saying "present it"."""

from __future__ import annotations

import base64
import html
import io
import json
import os
from dataclasses import dataclass, field
from pathlib import Path

E = html.escape

_GATES = [("errors", "Errors in the browser console"), ("offstage_beats", "Clicks with text off the stage"),
          ("clipped_beats", "Clicks with clipped text"), ("overlap_beats", "Clicks with text on text (judge by eye)"),
          ("reverse_mismatch_beats", "Clicks that differ after gliding forward or back"),
          ("stray_number_beats", "Clicks with a number not in the source"), ("sheet_identical", "Beat sheet unchanged")]
_INFO = [("font_min", "Smallest text, px on a 1920 stage"), ("words_max", "Most words on screen at one click"),
         ("new_words_max", "Most new words in one click")]


@dataclass
class DeckEntry:
    title: str                      # the deck's title
    reader: str                     # who it is for, as the owner says it
    deck_dir: Path                  # holds index.html and check/
    reader_model: str = ""          # the translation reasoning (ledger part 1)
    factcheck: dict = field(default_factory=dict)   # merged flags + "rulings": [{quote, ruling, fixed_to}]


def _jpeg(path: Path, width: int = 1400) -> str:
    from PIL import Image
    im = Image.open(path).convert("RGB")
    if im.width > width:
        im = im.resize((width, im.height * width // im.width))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=84)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def _fmt(v) -> str:
    return "yes" if v is True else "no" if v is False else "—" if v is None else str(v)


def results_page(entries: list[DeckEntry], out: str | Path, *, heading: str, intro: str = "",
                 questions: list[str] | None = None) -> Path:
    """Write the page to ``out`` (deck links are relative to it) and return its path."""
    out = Path(out).resolve()
    sums = [json.loads((e.deck_dir / "check" / "results.json").read_text())["summary"] for e in entries]
    head = "".join(f"<th>{E(e.reader)}</th>" for e in entries)
    gate_rows = "".join(f"<tr><td>{E(label)}</td>" + "".join(f"<td>{E(_fmt(s.get(k)))}</td>" for s in sums) + "</tr>"
                        for k, label in _GATES)
    # An entry without fact-check data shows "—": a zero there would be a default dressed as a measurement.
    core_cell = lambda e: str(len(e.factcheck.get("core_missing", []))) if e.factcheck else "—"  # noqa: E731
    open_cell = lambda e: (str(len([r for r in e.factcheck.get("rulings", []) if r.get("status") == "open"]))  # noqa: E731
                           if e.factcheck else "—")
    fc_rows = ("<tr><td>CORE facts missing (fact check)</td>"
               + "".join(f"<td>{core_cell(e)}</td>" for e in entries) + "</tr>"
               "<tr><td>Fact-check flags, open (not fixed, not ruled out)</td>"
               + "".join(f"<td>{open_cell(e)}</td>" for e in entries) + "</tr>")
    info_rows = "".join(f"<tr><td>{E(label)}</td>" + "".join(f"<td>{E(_fmt(s.get(k)))}</td>" for s in sums) + "</tr>"
                        for k, label in _INFO)
    sections = ""
    for e in entries:
        link = os.path.relpath(e.deck_dir / "index.html", out.parent)
        rulings = "".join(
            f"<tr><td>«{E(r.get('quote', ''))}»</td><td>{E(r.get('status', ''))}</td><td>{E(r.get('ruling', ''))}</td>"
            f"<td>{'«' + E(r['fixed_to']) + '»' if r.get('fixed_to') else ''}</td></tr>"
            for r in e.factcheck.get("rulings", []))
        sections += f"""
<section>
  <h2>{E(e.title)} <span class="for">for {E(e.reader)}</span></h2>
  <p class="open"><a href="{E(link)}">Open the deck</a> · F full screen · → next · ← back · P presenter view · S script · I why this scene</p>
  {f'<h3>How the reader was read</h3><pre>{E(e.reader_model)}</pre>' if e.reader_model else ''}
  {f'<h3>Fact-check flags and rulings</h3><div class="wrap"><table><tr><th>Words in the deck</th><th>Status</th><th>Ruling</th><th>Corrected to</th></tr>{rulings}</table></div>' if rulings else ''}
  <h3>Every rest point (one image per click)</h3>
  <img src="{_jpeg(e.deck_dir / 'check' / 'rest-sheet.png')}" alt="all rest frames">
  <h3>Half-way through every transition</h3>
  <img src="{_jpeg(e.deck_dir / 'check' / 'motion-sheet.png')}" alt="mid-transition frames">
</section>"""
    asks = "".join(f"<li>{E(q)}</li>" for q in (questions or []))
    page = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{E(heading)}</title>
<link rel="icon" href="data:,">
<style>
:root {{ --ink: #111; --ink2: #555; --line: #ddd; --bg: #fff; }}
* {{ box-sizing: border-box; }}
body {{ margin: 0; background: var(--bg); color: var(--ink); font: 17px/1.55 system-ui, -apple-system, "Segoe UI", sans-serif; }}
main {{ max-width: 1440px; margin: 0 auto; padding: 48px 16px 96px; }}
h1 {{ font-size: 40px; line-height: 1.1; margin: 0 0 12px; }}
h2 {{ font-size: 28px; margin: 56px 0 8px; border-top: 2px solid var(--ink); padding-top: 16px; }}
h2 .for {{ font-weight: 400; color: var(--ink2); font-size: 20px; }}
h3 {{ font-size: 16px; text-transform: uppercase; letter-spacing: .08em; color: var(--ink2); margin: 28px 0 10px; }}
p {{ margin: 0 0 12px; max-width: 900px; }}
.lede {{ font-size: 20px; color: var(--ink2); }}
ol.ask {{ font-size: 20px; padding-left: 24px; }}
.open {{ font-size: 18px; }} .open a {{ font-weight: 700; color: var(--ink); }}
table {{ border-collapse: collapse; width: 100%; margin: 8px 0 16px; font-size: 16px; }}
th, td {{ text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--line); vertical-align: top; }}
th {{ font-size: 13px; text-transform: uppercase; letter-spacing: .06em; color: var(--ink2); }}
img {{ display: block; width: 100%; height: auto; border: 1px solid var(--line); }}
.wrap {{ overflow-x: auto; }}
pre {{ white-space: pre-wrap; font: 14px/1.5 ui-monospace, Menlo, Consolas, monospace; background: #f6f6f6; padding: 14px; border-radius: 8px; margin: 0; }}
</style>
</head>
<body>
<main>
<h1>{E(heading)}</h1>
{f'<p class="lede">{E(intro)}</p>' if intro else ''}
{f'<h3>What I need from you</h3><ol class="ask">{asks}</ol>' if asks else ''}
<h2>Checks</h2>
<div class="wrap"><table><tr><th>Check</th>{head}</tr>{gate_rows}{fc_rows}</table></div>
<h3>For information, no pass mark</h3>
<div class="wrap"><table><tr><th>Measure</th>{head}</tr>{info_rows}</table></div>
{sections}
</main>
</body>
</html>
"""
    out.write_text(page)
    return out
