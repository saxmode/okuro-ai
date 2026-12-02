# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: PRISM v4 W2 — the render layer. Compose a solved Placement into a
#   12-col CSS-grid slide over the SHIPPED kit CSS (the kit gallery pipeline),
#   render it once via Playwright to (a) measure cell/slide heights for the
#   measure-guard, (b) screenshot the proof, and (c) ARM the rendered==gallery
#   contract for solver output (contract_test.check_contract on pipeline
#   fragments). Zero styling authored beyond kit classes + composed.css geometry.
# index:
#   compose_slide_html / SlideRenderer (measure/screenshot) / make_measure_fn
#   check_solver_contract
# AGENT_HEADER_END -->
"""Render solver output through the kit gallery pipeline.

A ``Placement`` becomes ``.composed-slide > .composed-row > .composed-cell`` with
each cell's ``grid-column: span N`` set from the solved spans and each cell's body
built by ``renderers.build`` (gallery-parity fragments). The page links the
shipped ``board/*.css`` so the SAME hand-authored CSS paints the slide — the
anti-drift guarantee. One render yields the measured heights the measure-guard
needs; the same fragments feed ``check_contract`` so drift from the gallery is a
CI failure (v4.1 C).
"""
from __future__ import annotations

import functools
import hashlib
import html as _html
import http.server
import json
import re
import socket
import socketserver
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from okuro.prism.solver.arrangements import arrangement_ids_for_spans
from okuro.prism.solver.candidates import Placement
from okuro.prism.solver.families import get_family
from okuro.prism.solver.renderers import EXT_MAX_FILL, build, gallery_max_html
from okuro.prism.solver.schema import Claim, SlidePlan
from okuro.prism.solver.solve import MeasureReport

KIT_ROOT = Path(__file__).resolve().parents[1] / "kit"
_CONTRACT_REF = KIT_ROOT / "tests" / "contract_reference.json"

_CSS = ["board/tokens.css", "board/theme.css", "board/components.css",
        "board/components-ext.css", "board/zoom-stage.css", "gallery/composed.css"]


def unit_content(unit_idx, plan, claims, col_span: int = 12) -> dict:
    """The content one placed unit hands its builder — never ``synthetic``."""
    u = plan.units[unit_idx]
    items = u.resolved_items(claims)
    chars = u.resolved_chars(claims)
    text = " ".join(claims[c].text for c in u.claim_ids if c in claims)
    # REAL per-item content (engine 2): the unit's claims' mined rows, truncated
    # to what this level renders (N of M). Empty -> the builder renders an empty
    # slot, never fixture fill (P1.5); compose_ladder reports the unit so
    # prism.strict can refuse it. col_span drives orphan-free tiling. Rows go in
    # at FULL width with the table's ``columns`` (P1.8): a table component renders
    # them all, a triple component binds the first three.
    cells: list[tuple[str, ...]] = []
    columns: tuple[str, ...] = ()
    for cid in u.claim_ids:
        if cid in claims:
            cells.extend(claims[cid].rows())
            columns = columns or claims[cid].columns
    return {"items": items, "chars": chars, "text": text,
            "col_span": col_span, "cells": cells[:items], "columns": list(columns)}


def _cell_content(unit_idx, plan, claims, col_span: int = 12) -> str:
    content = unit_content(unit_idx, plan, claims, col_span)
    frag = build(plan.units[unit_idx].component, content)
    # has_cells: does the unit carry items at all (not only the ones this level
    # renders) -- the same test the sentence rule used before the split.
    u = plan.units[unit_idx]
    has_cells = any(claims[c].content_items() for c in u.claim_ids if c in claims)
    frag = _with_sentence(frag, content["text"], has_cells)
    return frag + hidden_marker(frag, content["cells"])


_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")


def _plain(s: str) -> str:
    return _WS.sub(" ", _html.unescape(_TAG.sub(" ", s))).strip().lower()


def _with_sentence(frag: str, text: str, has_cells: bool) -> str:
    """The unit's own sentence, reaching the cell.

    Item components (card-set, matrix, beat-list, persona-row, ...) render their
    cells and nothing else, so a unit that SAYS something and also carries items
    lost the sentence here — 46 % of the authored L1-L3 text on the 2026-09-22
    rack-NAS proof run. When the component did not render the sentence itself,
    the cell carries it as a line of kit prose above the items. A component that
    renders ``text`` (statement, callout, prose, ...) is left untouched, and so is
    a text-only unit, which item builders already render as its one row.
    """
    sentence = (text or "").strip()
    if not (sentence and has_cells):
        return frag
    head = _plain(sentence)[:60]
    if head and head in _plain(frag):
        return frag
    return f'<div class="prose"><p>{_html.escape(sentence)}</p></div>{frag}'


#: The attribute that marks the "n of m shown" line. ``cell_fidelity`` drops the
#: element before scoring — it is the deck speaking, not the source.
HIDDEN_ATTR = "data-prism-hidden"
_WORDCH = re.compile(r"\w")


def _occurrences(needle: str, hay: str) -> int:
    """Whole-token occurrences, so a hidden "4" is not "shown" by "RS814"."""
    return len(re.findall(rf"(?<!\w){re.escape(needle)}(?!\w)", hay))


def visible_values(frag: str, rows: list) -> tuple[int, int, int, int]:
    """``(rows_shown, rows, values_shown, values)`` — MEASURED on the fragment.

    A value is every non-empty cell of every row the unit handed its component
    (a cell with no letter or digit, like "—", carries nothing and is not
    counted). It is shown when its text appears in the rendered fragment, the
    unit's own sentence line included; each occurrence covers one value, so five
    "n/a" cells need five. Measured rather than declared per builder: a slot
    table beside 37 builders is a second truth that drifts, and this reads what
    the reader actually gets.
    """
    text = _plain(frag)
    need: dict[str, int] = {}
    norm_rows: list[list[str]] = []
    for row in rows:
        vals = [_WS.sub(" ", str(v)).strip().lower() for v in row]
        vals = [v for v in vals if v and _WORDCH.search(v)]
        if vals:
            norm_rows.append(vals)
            for v in vals:
                need[v] = need.get(v, 0) + 1
    found = {v: min(k, _occurrences(v, text)) for v, k in need.items()}
    shown = sum(found.values())
    rows_shown = sum(1 for vals in norm_rows if any(found[v] for v in vals))
    return rows_shown, len(norm_rows), shown, sum(need.values())


#: The marker's own paint. `.muted` is a SHIPPED kit class (board/tokens.css:83
#: -> --fg-tertiary); the rest is inline because the deck viewer bakes the kit
#: CSS at build time (memory 4fe27938), so a NEW class would reach the reader
#: unstyled in every deck already deployed — and a demotion that renders as
#: unstyled body text is not a demotion.
#:
#: 14px and --fg-tertiary are the kit's OWN floors, not a taste: its numeric
#: gate (kit/tests/gate_harness.py) fails tertiary/muted text below 14px, and
#: --fg-muted (#616161) on --bg-base measures 3.4:1, under the 4.5 it also
#: enforces. --fg-tertiary (#7d7d7d) measures 5.2:1. The quiet version has to
#: stay legible or the demotion just trades one defect for a P3.5 one.
_MARKER_STYLE = "margin-top:10px;font-size:14px;line-height:1.4"


def hidden_marker(frag: str, rows: list) -> str:
    """A quiet "n of m shown" note for whatever the component left out, or "".

    Nothing drops silently (B12): a component that renders two of a row's three
    values, or one row of six, says so on the slide itself — so the marker is in
    every paint of the cell (viewer, export, measure) and its height is measured
    with the layout.

    P3.4 DEMOTED IT, and did not delete it. Measured on the 2026-09-23 deck: 34
    of these across 17 slides, each drawn as a ``.chart-annotation`` — the kit's
    treatment for a chart's CAPTION, with a 2px accent left rule. A caption is
    something the author wrote; this is the deck's own accounting, and 34 of
    them wearing the accent read as the machine talking over the document. The
    accent rule is the part that shouted, so that is the part that goes: same
    words, same element, same ``HIDDEN_ATTR`` (``cell_fidelity`` drops it
    before scoring and ``compose_ladder`` counts on that), now a footnote.

    The information stays REACHABLE, which is what P1.8 requires — the count is
    on the slide, in the export and in the measured height, exactly as before,
    and the title says where the rest of it lives. What changed is that it no
    longer outranks the content it annotates.
    """
    rows_shown, n_rows, shown, total = visible_values(frag, rows)
    if shown >= total:
        return ""
    text = f"{shown} of {total} values shown"
    if rows_shown < n_rows:
        text = f"{rows_shown} of {n_rows} rows · {text}"
    # Where the rest of it is, on hover — the affordance half. P1.8's promise is
    # that nothing is hidden silently, and "the full table in L4" is the half a
    # bare count does not give.
    return (f'<div class="muted" {HIDDEN_ATTR}="{total - shown}" '
            f'style="{_MARKER_STYLE}" '
            f'title="{_html.escape(text)} — every value is in this topic\'s L4">'
            f"{_html.escape(text)}</div>")


def headline_band(plan: SlidePlan, gutter_px: int) -> str:
    """The slide's leading ASSERTION as a composed row, or "" (P3.1).

    Emitted as a full-width ``composed-cell`` carrying
    ``data-component="statement-title"``, because that is the selector the
    SHIPPED kit CSS already styles, level-aware
    (``kit/gallery/composed.css``: a commanding hero band at L1, a compact
    header strip with an accent underline at L2/L3). No new class, no new
    stylesheet — the deck viewer bakes the kit CSS at build time, so a band that
    needed new CSS would render unstyled in every deck already deployed.

    It is CHROME, not a unit: ``plan.units`` is untouched, so the focal-count
    validator, the fit-sets, the emphasis quotas and the beam's column budget
    all see exactly what they saw before. Its height IS measured — the measure
    browser renders this same function (``SlideRenderer.measure``) — so the band
    cannot overflow a slide behind the overflow gate's back.
    """
    head = (getattr(plan, "headline", "") or "").strip()
    if not head:
        return ""
    sub = (getattr(plan, "subhead", "") or "").strip()
    brow = (getattr(plan, "eyebrow", "") or "").strip()
    num = (getattr(plan, "eyebrow_num", "") or "").strip()
    inner = ""
    if brow:
        # `.slide-eyebrow` + `.slide-num` are shipped kit classes
        # (board/components.css:77) — the numbered dot and tracked uppercase of
        # the reference anatomy, with no CSS of our own.
        dot = f'<span class="slide-num">{_html.escape(num)}</span>' if num else ""
        inner += f'<div class="slide-eyebrow">{dot}{_html.escape(brow)}</div>'
    inner += f'<div class="slide-title">{_html.escape(head)}</div>'
    if sub:
        inner += f'<p class="slide-lede">{_html.escape(sub)}</p>'
    return (f'<div class="composed-row" data-arrangement="" data-spans="12" '
            f'style="gap:{gutter_px}px; margin-bottom:{gutter_px}px;">'
            f'<div class="composed-cell" style="grid-column: span 12;" '
            f'data-component="statement-title" data-span="12" '
            f'data-emphasis="focal">{inner}</div></div>')


def compose_slide_html(
    p: Placement, plan: SlidePlan, claims: dict[str, Claim], brand: str,
    css_base: str | None, theme_css: str = "",
) -> str:
    """HTML for one composed slide, rendered by the SAME kit builders as the gallery.

    ``css_base`` set → a full standalone document linking the served kit CSS at that
    base (gallery / screenshot / measure paths). ``css_base=None`` → just the
    ``.composed-slide`` fragment (no <html>/<head>/<link>) for embedding in a host
    that already loads the kit CSS — the deck2 viewer's ComposedCell. Same markup
    either way, so what ships is byte-identical to what the gallery/contract test
    verifies (no re-render, no cross-language drift).

    ``theme_css`` (standalone documents only) is the deck's baked kit theme as a
    ``:root{}`` block, placed AFTER the kit sheets so it wins over the default
    ``theme.css`` exactly as the viewer's ``:host{}`` block does. Without it a
    deck painted in a customer's typeface was measured in okuro's."""
    fam = get_family(plan.family)
    rows_html = []
    for r in p.rows:
        cells = []
        for c in r.cells:
            span = f"grid-column: span {c.span};"
            if c.unit is None:
                cells.append(f'<div class="composed-cell spacer" style="{span}"></div>')
            else:
                u = plan.units[c.unit]
                body = _cell_content(c.unit, plan, claims, c.span)
                cells.append(
                    f'<div class="composed-cell" style="{span}" data-unit="{c.unit}" '
                    f'data-component="{u.component}" data-span="{c.span}" '
                    f'data-emphasis="{u.emphasis}">{body}</div>'
                )
        gap = f"gap:{fam.gutter_px}px; margin-bottom:{fam.gutter_px}px;"
        # P4.1: name the row grammar in the DOM. Derived from the solved spans via
        # the arrangement bridge, so it is a READING of the geometry, never a
        # restatement of what the plan asked for — the two can disagree and that
        # disagreement is exactly what the eyes-on-glass proof needs to show.
        # Empty (no library arrangement names this shape) renders as "" rather
        # than a guess.
        arrs = ",".join(arrangement_ids_for_spans(r.spans, plan.family))
        rows_html.append(
            f'<div class="composed-row" data-arrangement="{arrs}" '
            f'data-spans="{"|".join(str(s) for s in r.spans)}" style="{gap}">'
            + "".join(cells) + "</div>"
        )
    # P3.1: the assertion leads. Prepended, so it is the first thing in the
    # flex column and the first thing the reader's eye lands on.
    body = "\n".join([headline_band(plan, fam.gutter_px)] + rows_html).strip()
    # data-archetype="composed" makes the composed slide a first-class citizen of
    # the numeric gate, which keys its per-slide checks off `[data-archetype]`.
    # Additive only: the gate reads composed-ness from the CSS class, so a slide
    # whose HTML was persisted before this marker existed still gates correctly.
    # data-theme rides on the slide itself so the fragment path (css_base=None)
    # still themes without the <html data-theme> wrapper it does not emit.
    slide = (f'<div class="composed-slide" data-archetype="composed" '
             f'data-theme="{brand}" data-level="{plan.level}" '
             f'data-family="{plan.family}">{body}</div>')
    if css_base is None:
        return slide  # embeddable fragment: host supplies the kit CSS + theme root
    links = "\n".join(f'<link rel="stylesheet" href="{css_base}/{c}">' for c in _CSS)
    theme = f"<style>{theme_css}</style>" if theme_css else ""
    return (f'<!doctype html><html lang="en" data-theme="{brand}"><head>'
            f'<meta charset="utf-8">{links}{theme}</head><body>{slide}</body></html>')


# ── measurement JS ────────────────────────────────────────────────────────────

_MEASURE_JS = r"""
() => {
  const slide = document.querySelector('.composed-slide');
  const cells = Array.from(document.querySelectorAll('.composed-cell[data-unit]'));
  const sb = slide.getBoundingClientRect();
  // P4.2: BOXES, not just heights. The geometry linter's collision and visual-
  // imbalance legs are pure box arithmetic, so the measure path has to carry the
  // full rect (x/y/w/h) for the slide, every cell, and every painted leaf inside
  // a cell. Heights alone cannot see an overlap or locate a centroid.
  const box = (el) => {
    const r = el.getBoundingClientRect();
    return {x: r.left - sb.left, y: r.top - sb.top, w: r.width, h: r.height};
  };
  // A painted leaf = an element with no element children that occupies area. It is
  // what the eye reads as visual mass, so it is what the centroid weighs.
  const leaves = [];
  for (const c of cells) {
    for (const el of c.querySelectorAll('*')) {
      if (el.children.length) continue;
      const r = el.getBoundingClientRect();
      if (r.width <= 0 || r.height <= 0) continue;
      const st = getComputedStyle(el);
      if (st.visibility === 'hidden' || st.display === 'none') continue;
      if (parseFloat(st.opacity) < 0.05) continue;   // aeslides min_opacity
      leaves.push({unit: +c.getAttribute('data-unit'), ...box(el)});
    }
  }
  return {
    slide_height: Math.round(sb.height),
    slide: {x: 0, y: 0, w: sb.width, h: sb.height},
    rows: Array.from(document.querySelectorAll('.composed-row')).map((r) => ({
      arrangement: r.getAttribute('data-arrangement') || '',
      spans: r.getAttribute('data-spans') || '',
      ...box(r),
    })),
    cells: cells.map((c) => ({
      unit: +c.getAttribute('data-unit'),
      component: c.getAttribute('data-component'),
      span: +c.getAttribute('data-span'),
      height: Math.round(c.getBoundingClientRect().height),
      ...box(c),
    })),
    leaves: leaves,
  };
}
"""

# skeleton (tag + sorted class tree, text elided) — identical rule to contract_test.
_SKELETON_JS = r"""
(sel) => {
  const skel = (el) => {
    const cls = Array.from(el.classList).sort().join('.');
    const kids = Array.from(el.children).map(skel).join('');
    return '<' + el.tagName.toLowerCase() + (cls ? '.' + cls : '') + '>' + kids;
  };
  const el = document.querySelector(sel);
  return el ? skel(el) : null;
}
"""


def _free_port() -> int:
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


def _hash(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:16]


class SlideRenderer:
    """Holds a served kit + a Playwright page; renders/measures composed slides."""

    def __init__(self, page, base: str) -> None:
        self.page = page
        self.base = base
        #: The deck's baked kit theme as a `:root{}` block ("" = the kit's
        #: default theme.css). Set once per deck via `use_theme`.
        self.theme_css = ""

    def use_theme(self, tokens: dict[str, str] | None) -> None:
        """Measure every following slide in THIS deck's paint — the same
        tokens the viewer injects, so a height is measured in the typeface and
        sizes the reader will see."""
        from okuro.prism.theme import tokens_css

        self.theme_css = tokens_css(tokens or {}, ":root") if tokens else ""

    def _load(self, html: str) -> None:
        self.page.set_content(html, wait_until="networkidle")
        self.page.wait_for_timeout(80)

    def measure(
        self, p: Placement, plan: SlidePlan, claims: dict[str, Claim], brand: str,
        viewport: int = 1920,
    ) -> dict:
        self.page.set_viewport_size({"width": viewport, "height": 1080})
        self._load(compose_slide_html(p, plan, claims, brand, self.base, self.theme_css))
        return self.page.evaluate(_MEASURE_JS)

    def screenshot(
        self, p: Placement, plan: SlidePlan, claims: dict[str, Claim], brand: str,
        out_path: Path, viewport: int = 1920,
    ) -> None:
        self.page.set_viewport_size({"width": viewport, "height": 1080})
        self._load(compose_slide_html(p, plan, claims, brand, self.base, self.theme_css))
        el = self.page.query_selector(".composed-slide")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        el.screenshot(path=str(out_path))

    def screenshot_bytes(
        self, p: Placement, plan: SlidePlan, claims: dict[str, Claim], brand: str,
        viewport: int = 1920,
    ) -> bytes:
        """P4.2 PIXEL LEG. The whitespace check is a local-variance map over
        PIXELS — the DOM cannot see it, because a cell can be full-height and
        visually empty. ``screenshot`` writes a file for the proof harness; this
        returns the PNG in memory so the linter can measure without touching disk.
        """
        self.page.set_viewport_size({"width": viewport, "height": 1080})
        self._load(compose_slide_html(p, plan, claims, brand, self.base, self.theme_css))
        el = self.page.query_selector(".composed-slide")
        return el.screenshot(type="png")

    def measure_and_shoot(
        self, p: Placement, plan: SlidePlan, claims: dict[str, Claim], brand: str,
        viewport: int = 1920,
    ) -> tuple[dict, bytes]:
        """Both legs from ONE render — the linter needs boxes AND pixels of the
        same paint. Measuring and screenshotting separately re-renders, and a
        re-render is a second sample: fonts settle, and the two legs would then
        describe different images."""
        self.page.set_viewport_size({"width": viewport, "height": 1080})
        self._load(compose_slide_html(p, plan, claims, brand, self.base, self.theme_css))
        boxes = self.page.evaluate(_MEASURE_JS)
        el = self.page.query_selector(".composed-slide")
        return boxes, el.screenshot(type="png")

    def fragment_skeleton(self, component: str, html: str) -> str:
        page_html = (f'<!doctype html><html data-theme="okuro"><head><meta charset="utf-8">'
                     + "".join(f'<link rel="stylesheet" href="{self.base}/{c}">' for c in _CSS)
                     + f'</head><body><div id="probe">{html}</div></body></html>')
        self._load(page_html)
        return self.page.evaluate(_SKELETON_JS, "#probe > *")


def make_measure_fn(renderer: SlideRenderer, viewport: int = 1920, lint: bool = False):
    """A MeasureFn for solve.solve: renders once, returns overflow/orphan report.
    Orphan = a content cell shorter than a row-unit sitting alone in its row.

    ``lint=True`` (P4.3) additionally runs the geometry linter over the SAME
    render — one paint, both verdicts — and attaches the ``LintReport`` so
    ``solve`` can hard-filter collisions and rerank near-ties on geometry. Left
    off by default so existing callers keep their exact render cost.
    """
    from okuro.prism.solver.solve import _ORPHAN_MIN_PX

    def fn(p: Placement, plan: SlidePlan, claims: dict[str, Claim], brand: str) -> MeasureReport:
        if lint:
            from okuro.prism.solver.geometry_lint import lint_geometry

            m, png = renderer.measure_and_shoot(p, plan, claims, brand, viewport)
            report = lint_geometry(m, png)
        else:
            m = renderer.measure(p, plan, claims, brand, viewport)
            report = None
        heights = {c["unit"]: c["height"] for c in m["cells"]}
        orphan = False
        for r in p.rows:
            content_cells = [c for c in r.cells if c.unit is not None]
            if len(content_cells) == 1 and len(r.cells) == 1:
                h = heights.get(content_cells[0].unit, 0)
                if h < _ORPHAN_MIN_PX:
                    orphan = True
        detail = f'{m["slide_height"]}px, {len(m["cells"])} cells'
        if report is not None:
            detail += (f', geometry {"clean" if report.clean else "FAILED"} '
                       f'(score {report.composition_score():.3f})')
        return MeasureReport(
            slide_height_px=float(m["slide_height"]),
            overflow=False,   # budget comparison is applied in solve() per level
            orphan=orphan,
            detail=detail,
            lint=report,
        )

    return fn


@contextmanager
def serving_kit() -> Iterator[SlideRenderer]:
    """Serve the kit over http + a headless page, yield a SlideRenderer."""
    from playwright.sync_api import sync_playwright

    port = _free_port()
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(KIT_ROOT))
    httpd = socketserver.TCPServer(("127.0.0.1", port), handler)
    httpd.allow_reuse_address = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(device_scale_factor=1)
            try:
                yield SlideRenderer(page, base)
            finally:
                browser.close()
    finally:
        httpd.shutdown()


def check_solver_contract(renderer: SlideRenderer) -> list[str]:
    """ARM the rendered==gallery contract for solver output (v4.1 C): render each
    pipeline component fragment at gallery max fill, capture its skeleton, and
    diff against contract_reference.json. Returns the drift list ([] = armed)."""
    reference = json.loads(_CONTRACT_REF.read_text())["corpus"]
    drift: list[str] = []
    for comp, html in gallery_max_html().items():
        key = f"component:{comp}"
        skel = renderer.fragment_skeleton(comp, html)
        ref = reference.get(key)
        if ref is None:
            drift.append(f"{key}: no reference specimen")
        elif skel is None:
            drift.append(f"{key}: pipeline produced no fragment")
        elif _hash(skel) != ref["skeleton_hash"]:
            drift.append(f"{key}: skeleton drift — pipeline {_hash(skel)} != gallery {ref['skeleton_hash']}")
    return drift


__all__ = [
    "compose_slide_html", "SlideRenderer", "make_measure_fn", "serving_kit",
    "check_solver_contract", "KIT_ROOT", "unit_content",
]
