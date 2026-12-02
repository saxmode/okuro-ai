# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The render check for stage decks — every rest point and both glide
#   directions in a headless browser with a faked clock, gated on what breaks a
#   deck (errors, text off stage or clipped, text on text, reversal mismatch,
#   numbers not in the source, a changed beat sheet). Writes frames + contact sheets.
# index: SNAP_JS | diff_states | text_checks | numbers | norm | sheet | check | GATES | passed
# AGENT_HEADER_END -->
"""Render-check a stage deck.

Checks at every rest point (a whole-number beat):
  offstage   visible text that leaves the 1920x1080 stage
  clipped    visible text cut by an overflow:hidden box or overflowing its own box
  overlap    two visible texts covering each other (more than 20 % of the smaller one); a flag
             is judged by eye, because a deliberate badge on a button trips it too
  font       the smallest visible text size, in stage pixels
  words      visible words, and words new since the previous beat
  numbers    every number on screen that does not appear in the source
Checks across beats:
  reverse    the state after a real forward glide and after a real backward glide equals the
             jumped-to state; elements that change on their own within one second at rest are
             ambient and excluded
  errors     console errors and uncaught exceptions
  sheet      the deck's say / hint / scene ids / beat counts equal the beat sheet

Calibrated on a hand-built 44-beat keynote: no failures; its two overlap flags were deliberate.
Needs Playwright with the headless Chromium shell (``okuro[browser]``, then
``playwright install --only-shell chromium``); never a visible browser.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

GATES = ("errors", "offstage_beats", "clipped_beats", "overlap_beats", "reverse_mismatch_beats", "stray_number_beats")


def _playwright():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as e:  # optional extra
        raise RuntimeError("the stage check needs Playwright: install okuro[browser], then "
                           "`playwright install --only-shell chromium` (headless shell only)") from e
    return sync_playwright


W, H = 1920, 1080
SETTLE_MS, MID_MS = 3500, 500

SNAP_JS = r"""
() => {
  const stage = document.getElementById('stage');
  if (!stage.dataset.hxDone) { let i = 0; stage.querySelectorAll('*').forEach(n => { n.dataset.hx = i++; }); stage.dataset.hxDone = 1; }
  const sr = stage.getBoundingClientRect(), k = sr.width / 1920;
  const effOpacity = n => { let o = 1; for (let e = n; e && e !== stage.parentElement; e = e.parentElement) o *= +getComputedStyle(e).opacity; return o; };
  const animated = n => { for (let e = n; e && e !== stage; e = e.parentElement) { const cs = getComputedStyle(e); if (cs.animationName && cs.animationName !== 'none') return true; } return false; };
  const ownText = n => [...n.childNodes].filter(c => c.nodeType === 3).map(c => c.textContent).join('').replace(/\s+/g, ' ').trim();
  const out = [];
  stage.querySelectorAll('[data-hx]').forEach(n => {
    const cs = getComputedStyle(n);
    if (cs.visibility === 'hidden' || cs.display === 'none') return;
    const r = n.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) return;
    const o = effOpacity(n);
    if (o < 0.02) return;
    const t = ownText(n);
    let clip = null;
    if (t) {
      for (let e = n.parentElement; e && e !== stage; e = e.parentElement) {
        const ov = getComputedStyle(e).overflow;
        if (/hidden|clip/.test(ov)) { const q = e.getBoundingClientRect(); clip = [(q.left - sr.left) / k, (q.top - sr.top) / k, (q.right - sr.left) / k, (q.bottom - sr.top) / k]; break; }
      }
    }
    const selfOver = t && /hidden|clip/.test(cs.overflow) && (n.scrollWidth > n.clientWidth + 2 || n.scrollHeight > n.clientHeight + 2);
    out.push({ hx: +n.dataset.hx, tag: n.tagName.toLowerCase(), cls: (n.getAttribute('class') || '').slice(0, 60),
      x0: (r.left - sr.left) / k, y0: (r.top - sr.top) / k, x1: (r.right - sr.left) / k, y1: (r.bottom - sr.top) / k,
      o: Math.round(o * 1000) / 1000, t, fs: t ? parseFloat(cs.fontSize) : 0, amb: animated(n), clip, selfOver,
      anc: (() => { const a = []; for (let e = n.parentElement; e && e !== stage; e = e.parentElement) a.push(+e.dataset.hx); return a; })() });
  });
  return out;
}
"""

SHEET_JS = r"""() => JSON.stringify(SHOW.map(s => ({ id: s.id, beats: s.beats.map(b => [b.say || '', b.hint || '']) })))"""


def key_state(snap, ambient):
    return {e["hx"]: e for e in snap if e["hx"] not in ambient and not e["amb"] and e["o"] >= 0.05}


def diff_states(a, b, tol_px=2.0, tol_o=0.03):
    bad = []
    for hx in set(a) | set(b):
        ea, eb = a.get(hx), b.get(hx)
        if ea is None or eb is None:
            e = ea or eb
            if e["o"] >= 0.1:
                bad.append({"hx": hx, "what": "only in one state", "cls": e["cls"], "t": e["t"][:40]})
            continue
        dpx = max(abs(ea[c] - eb[c]) for c in ("x0", "y0", "x1", "y1"))
        if dpx > tol_px or abs(ea["o"] - eb["o"]) > tol_o:
            bad.append({"hx": hx, "what": f"moved {dpx:.1f}px, opacity {ea['o']}->{eb['o']}", "cls": ea["cls"], "t": ea["t"][:40]})
    return bad


def text_checks(snap, source_nums):
    texts = [e for e in snap if e["t"] and e["o"] >= 0.5]
    off, clipped, overlap = [], [], []
    for e in texts:
        if e["x0"] < -2 or e["y0"] < -2 or e["x1"] > W + 2 or e["y1"] > H + 2:
            off.append(e["t"][:50])
        c = e["clip"]
        if e["selfOver"] or (c and (e["x0"] < c[0] - 2 or e["y0"] < c[1] - 2 or e["x1"] > c[2] + 2 or e["y1"] > c[3] + 2)):
            clipped.append(e["t"][:50])
    for i, a in enumerate(texts):
        for b in texts[i + 1:]:
            if a["hx"] in b["anc"] or b["hx"] in a["anc"]:
                continue
            ix = min(a["x1"], b["x1"]) - max(a["x0"], b["x0"])
            iy = min(a["y1"], b["y1"]) - max(a["y0"], b["y0"])
            if ix <= 0 or iy <= 0:
                continue
            small = min((a["x1"] - a["x0"]) * (a["y1"] - a["y0"]), (b["x1"] - b["x0"]) * (b["y1"] - b["y0"]))
            if small > 0 and ix * iy / small > 0.2:
                overlap.append(f"{a['t'][:30]} / {b['t'][:30]}")
    words = " ".join(e["t"] for e in texts)
    nums = numbers(words)
    stray = sorted({n for n in nums if source_nums is not None and norm(n) not in source_nums})
    return {"offstage": off, "clipped": clipped, "overlap": overlap,
            "font_min": min([e["fs"] for e in texts], default=0), "words": len(words.split()),
            "wordset": sorted(set(words.lower().split())), "stray_numbers": stray, "text": [e["t"] for e in texts]}


# Thousands grouped with , ’ ' or a narrow / no-break space (3,512 · 3’512 · 3 512) read as one integer;
# otherwise a comma is a decimal point (German 1,6 = 1.6).
NUM = re.compile(r"\d{1,3}(?:[,\u2019'\u202f\u00a0]\d{3})+(?!\d)|\d+(?:[.,]\d+)?")
GROUP = re.compile(r"[,\u2019'\u202f\u00a0](?=\d{3}(?!\d))")


def numbers(text):
    return NUM.findall(text)


def norm(n):
    if re.fullmatch(r"\d{1,3}(?:[,\u2019'\u202f\u00a0]\d{3})+", n):
        return float(GROUP.sub("", n))
    try:
        return float(n.replace(",", "."))
    except ValueError:
        return n


def sheet(paths, labels, out, cols=4, tw=480):
    th = tw * H // W
    try:   # a font with umlauts and arrows; the built-in one has neither
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 16)
    except OSError:
        font = ImageFont.load_default(size=16)
    rows = (len(paths) + cols - 1) // cols
    img = Image.new("RGB", (cols * tw + (cols + 1) * 8, rows * (th + 30) + 8), (24, 24, 26))
    d = ImageDraw.Draw(img)
    for i, (p, lab) in enumerate(zip(paths, labels)):
        x, y = 8 + (i % cols) * (tw + 8), 8 + (i // cols) * (th + 30)
        img.paste(Image.open(p).convert("RGB").resize((tw, th)), (x, y))
        d.text((x, y + th + 6), lab, fill=(200, 200, 200), font=font)
    img.save(out)


def check(deck_html: str | Path, out_dir: str | Path, source: str | Path | None = None,
          show: str | Path | None = None) -> dict:
    """Render-check one built deck; write frames, contact sheets and results.json to
    ``out_dir`` and return the results (``summary`` holds the gate counts).

    The whole browser session runs through :func:`okuro.offloop.call_off_loop`,
    so a caller on an event-loop thread gets a check rather than Playwright's
    sync-API refusal (a plain call where no loop runs, e.g. the CLI or
    ``asyncio.to_thread`` in prism_stage_check)."""
    from okuro.offloop import call_off_loop

    return call_off_loop(_check, deck_html, out_dir, source, show)


def _check(deck_html: str | Path, out_dir: str | Path, source: str | Path | None,
           show: str | Path | None) -> dict:
    sync_playwright = _playwright()
    out = Path(out_dir)
    (out / "rest").mkdir(parents=True, exist_ok=True)
    (out / "mid").mkdir(parents=True, exist_ok=True)
    source_nums = None
    if source:
        source_nums = {norm(n) for n in numbers(Path(source).read_text())}
    errors = []
    res = {"deck": str(Path(deck_html).resolve()), "beats": []}
    with sync_playwright() as pw:
        br = pw.chromium.launch(headless=True)
        page = br.new_page(viewport={"width": W, "height": H}, device_scale_factor=1)
        page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
        page.on("console", lambda m: errors.append(f"console.{m.type}: {m.text}") if m.type == "error" else None)
        page.clock.install(time=datetime(2026, 10, 27, 10, 0, 0))
        page.goto(Path(deck_html).resolve().as_uri())
        page.clock.run_for(1500)
        page.evaluate("document.fonts.ready.then(() => 1)")
        info = page.evaluate("() => ({ n: Show.flat.length, ids: SHOW.map(s => s.id), titles: SHOW.map(s => s.title), flat: Show.flat.map(f => [f.s, f.b]) })")
        n = info["n"]
        res["scenes"], res["n_beats"] = info["ids"], n
        labels = [f"{f[0] + 1}.{f[1] + 1} {info['titles'][f[0]][:34]}" for f in info["flat"]]

        # 1 · jump to every rest point: checks, screenshot, ambient detection (what moves on its own in 1 s)
        rest, ambient, prev_words = [], set(), set()
        for k in range(n):
            page.evaluate(f"Show.go({k})")
            page.clock.run_for(100)
            s1 = page.evaluate(SNAP_JS)
            page.screenshot(path=str(out / "rest" / f"{k:02d}.png"), animations="disabled")
            page.clock.run_for(1000)
            s2 = page.evaluate(SNAP_JS)
            amb = {d["hx"] for d in diff_states(key_state(s1, set()), key_state(s2, set()))}
            ambient |= amb
            tc = text_checks(s1, source_nums)
            new_words = len(set(tc["wordset"]) - prev_words)
            prev_words = set(tc["wordset"])
            rest.append(s1)
            res["beats"].append({"k": k, "label": labels[k], "offstage": tc["offstage"], "clipped": tc["clipped"],
                                 "overlap": tc["overlap"], "font_min": tc["font_min"], "words": tc["words"], "text": tc["text"],
                                 "new_words": new_words, "stray_numbers": tc["stray_numbers"]})
        res["ambient_elements"] = len(ambient)

        # 2 · real glides with the keyboard, forward then backward; compare with the jumped-to state
        page.evaluate("Show.go(0)")
        page.clock.run_for(200)
        fwd_bad, back_bad = {}, {}
        for k in range(1, n):
            page.keyboard.press("ArrowRight")
            page.clock.run_for(MID_MS)
            page.screenshot(path=str(out / "mid" / f"{k:02d}.png"), animations="disabled")
            page.clock.run_for(SETTLE_MS)
            d = diff_states(key_state(rest[k], ambient), key_state(page.evaluate(SNAP_JS), ambient))
            if d:
                fwd_bad[k] = d[:6]
        for k in range(n - 2, -1, -1):
            page.keyboard.press("ArrowLeft")
            page.clock.run_for(SETTLE_MS)
            d = diff_states(key_state(rest[k], ambient), key_state(page.evaluate(SNAP_JS), ambient))
            if d:
                back_bad[k] = d[:6]
        res["reverse_forward_mismatch"] = fwd_bad
        res["reverse_backward_mismatch"] = back_bad

        # 3 · the beat sheet is the shared one
        if show:
            mine = page.evaluate(SHEET_JS)
            ref = br.new_page()
            ref.set_content(f"<script>{Path(show).read_text()}\nwindow.__s = ({SHEET_JS})();</script>")
            res["sheet_identical"] = ref.evaluate("window.__s") == mine
            ref.close()
        br.close()
    res["errors"] = errors

    sheet([out / "rest" / f"{k:02d}.png" for k in range(n)], labels, out / "rest-sheet.png")
    sheet([out / "mid" / f"{k:02d}.png" for k in range(1, n)], [f"to {lab}" for lab in labels[1:]], out / "motion-sheet.png")

    b = res["beats"]
    res["summary"] = {
        "beats": n,
        "errors": len(errors),
        "offstage_beats": sum(1 for x in b if x["offstage"]),
        "clipped_beats": sum(1 for x in b if x["clipped"]),
        "overlap_beats": sum(1 for x in b if x["overlap"]),
        "font_min": min((x["font_min"] for x in b if x["font_min"]), default=0),
        "words_max": max(x["words"] for x in b),
        "new_words_max": max(x["new_words"] for x in b[1:]) if n > 1 else 0,
        "reverse_mismatch_beats": len(set(fwd_bad) | set(back_bad)),
        "stray_number_beats": sum(1 for x in b if x["stray_numbers"]) if source_nums is not None else None,
        "sheet_identical": res.get("sheet_identical"),
    }
    (out / "results.json").write_text(json.dumps(res, indent=1, ensure_ascii=False))
    return res




def passed(summary: dict) -> bool:
    """True when every gate is 0 and the beat sheet is unchanged (``None`` = not checked).
    Overlap flags still need a look at their frames before they count as a real failure."""
    return all(not summary.get(g) for g in GATES) and summary.get("sheet_identical") is not False
