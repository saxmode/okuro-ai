// SPDX-License-Identifier: Apache-2.0
/**
 * POINTING AT LINES (co-presence, gap 5). `ui_point(note:<id>, quote)` names
 * words inside a note — copied from note_get — and okuro lands beside them in
 * the open editor with the words highlighted, so an answer POINTS instead of
 * quoting. Anchored by the QUOTED TEXT, never by line numbers: a rendered
 * note has no stable lines.
 *
 * FINDING (`findQuote`). The editor's text nodes are read in order, across
 * marks (one word may span a bold and a plain node) and blocks (a block or a
 * line break between two nodes counts as a space). Two passes, and in each the
 * FIRST match wins:
 *   1. EXACT — whitespace-insensitive: any run of whitespace is one space.
 *              The raw-markdown editor (CodeMirror) matches here, as does any
 *              plain line in the rendered one.
 *   2. LOOSE — letters and digits only (spacing ignored), case-folded,
 *              after dropping the quote's markdown a rendered editor does not
 *              show as text (list numbers, link targets). note_get answers raw
 *              markdown; the Live editor (ProseMirror) shows "**Buy** milk" as
 *              "Buy milk".
 * Text inside a widget (contenteditable=false) or hidden from assistive tech
 * is not the note's text — but the widget still parts the words around it:
 * the Live editor draws a soft line break as `<span contenteditable=false>`
 * (measured 2026-11-05), so a skipped widget counts as a space.
 *
 * SHOWING (`showQuote` / `clearQuote`). The CSS Custom Highlight API paints
 * the range (`::highlight(okuro-quote)`, shell/styles/chat-panel.css) WITHOUT
 * touching the editor's DOM — ProseMirror and CodeMirror own theirs, and a
 * wrapping span would be an edit. Where the API is missing nothing is
 * painted; okuro still lands beside the words (`quoteRect`).
 *
 * The store (copresence.ts) owns the lifecycle: painted when okuro arrives,
 * cleared when the user clicks it home or the next trip starts.
 */

/** The highlight's name — `::highlight(okuro-quote)` in chat-panel.css. */
export const QUOTE_HIGHLIGHT = "okuro-quote";

/** A LOOSE needle shorter than this matches inside any word: not a find. */
const LOOSE_MIN = 4;

/** Elements that start a new line of text (a boundary counts as a space). */
const BLOCK = new Set([
  "ADDRESS", "ARTICLE", "ASIDE", "BLOCKQUOTE", "DD", "DETAILS", "DIV", "DL", "DT", "FIELDSET", "FIGCAPTION",
  "FIGURE", "FOOTER", "FORM", "H1", "H2", "H3", "H4", "H5", "H6", "HEADER", "HR", "LI", "MAIN", "NAV", "OL", "P",
  "PRE", "SECTION", "SUMMARY", "TABLE", "TBODY", "TD", "TFOOT", "TH", "THEAD", "TR", "UL",
]);

const WORD = /[\p{L}\p{N}]/u;
const SPACE = /\s/;

/** Where one character of the searched text came from. */
interface Pos {
  node: Text;
  offset: number;
  end: number;
}

function blockOf(node: Node, root: Element): Node {
  for (let a = node.parentElement; a && a !== root; a = a.parentElement) if (BLOCK.has(a.tagName)) return a;
  return root;
}

/**
 * The text of `root` as one string, and where each of its characters came
 * from (null = a space that stands for a block boundary, not a character).
 */
function textMap(root: Element, loose: boolean): { text: string; at: (Pos | null)[] } {
  const chars: string[] = [];
  const at: (Pos | null)[] = [];
  let spaced = true; // nothing yet, or the last character is a space
  let boundary = false;
  let block: Node | null = null;
  const space = (pos: Pos | null) => {
    if (spaced) return;
    chars.push(" ");
    at.push(pos);
    spaced = true;
  };
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT, {
    acceptNode: (n) => {
      if (n.nodeType === Node.TEXT_NODE) return NodeFilter.FILTER_ACCEPT;
      const el = n as Element;
      if (el.getAttribute("contenteditable") === "false" || el.getAttribute("aria-hidden") === "true") {
        boundary = true; // skipped, but it stands between two words
        return NodeFilter.FILTER_REJECT;
      }
      if (el.tagName === "SCRIPT" || el.tagName === "STYLE") return NodeFilter.FILTER_REJECT;
      return el.tagName === "BR" ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_SKIP;
    },
  });
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    if (n.nodeType !== Node.TEXT_NODE) {
      boundary = true; // a <br>
      continue;
    }
    const node = n as Text;
    const b = blockOf(node, root);
    if (block && b !== block) boundary = true;
    block = b;
    if (boundary && !loose) space(null);
    boundary = false;
    const s = node.data;
    if (!loose) {
      for (let i = 0; i < s.length; i++) {
        const c = s[i]!;
        if (SPACE.test(c)) space({ node, offset: i, end: i + 1 });
        else {
          chars.push(c);
          at.push({ node, offset: i, end: i + 1 });
          spaced = false;
        }
      }
      continue;
    }
    let i = 0;
    for (const ch of s) {
      if (WORD.test(ch)) {
        const low = ch.toLowerCase();
        for (let k = 0; k < low.length; k++) {
          chars.push(low[k]!);
          at.push({ node, offset: i, end: i + ch.length });
        }
      }
      i += ch.length;
    }
  }
  return { text: chars.join(""), at };
}

/** The EXACT needle: whitespace runs are one space. */
export function exactNeedle(quote: string): string {
  return quote.replace(/\s+/g, " ").trim();
}

/** The LOOSE needle: the quote's words without the markdown a rendered
 *  editor shows differently, letters and digits only, case-folded. */
export function looseNeedle(quote: string): string {
  const shown = quote
    .replace(/!\[[^\]]*\]\([^)]*\)/g, "") // an image shows no text
    .replace(/\[([^\]]*)\]\([^)]*\)/g, "$1") // a link shows its text
    .replace(/(^|\n)[ \t]*(?:[-*+]|\d{1,9}[.)])[ \t]+/g, "$1"); // a list item's number is drawn, not text
  let out = "";
  for (const ch of shown) if (WORD.test(ch)) out += ch.toLowerCase();
  return out;
}

/** The first passage of `root` that says `quote`, or null. See the header. */
export function findQuote(root: Element, quote: string): Range | null {
  for (const loose of [false, true]) {
    const needle = loose ? looseNeedle(quote) : exactNeedle(quote);
    if (!needle || (loose && needle.length < LOOSE_MIN)) continue;
    const { text, at } = textMap(root, loose);
    const i = text.indexOf(needle);
    if (i < 0) continue;
    // The needle is trimmed: its first and last characters are real ones.
    const a = at[i];
    const b = at[i + needle.length - 1];
    if (!a || !b) continue;
    const range = document.createRange();
    range.setStart(a.node, a.offset);
    range.setEnd(b.node, b.end);
    return range;
  }
  return null;
}

// ── showing ───────────────────────────────────────────────────────────

/** The passage okuro is showing (painted or not — the blob lands beside it). */
let shown: Range | null = null;

function registry(): HighlightRegistry | null {
  if (typeof CSS === "undefined" || typeof Highlight !== "function") return null;
  return (CSS as { highlights?: HighlightRegistry }).highlights ?? null;
}

/** Paint `range` (where the browser can) and remember it. True = painted. */
export function showQuote(range: Range): boolean {
  shown = range;
  const reg = registry();
  if (!reg) return false;
  reg.set(QUOTE_HIGHLIGHT, new Highlight(range));
  return true;
}

/** The passage is no longer shown: its paint goes. */
export function clearQuote(): void {
  shown = null;
  registry()?.delete(QUOTE_HIGHLIGHT);
}

/** The shown passage, if any (tests, the layer's spot). */
export function shownQuote(): Range | null {
  return shown;
}

function rectOf(range: Range): DOMRect | null {
  if (typeof range.getBoundingClientRect !== "function") return null;
  const r = range.getBoundingClientRect();
  return r.width || r.height ? r : null;
}

/** Where the shown passage is, if it lies inside `el` and is laid out —
 *  okuro sits beside it. Null once its text is gone (an editor re-render). */
export function quoteRect(el: HTMLElement): DOMRect | null {
  if (!shown || !shown.startContainer.isConnected || !el.contains(shown.startContainer)) return null;
  return rectOf(shown);
}

const REDUCED = "(prefers-reduced-motion: reduce)";
/** The passage is in view when it is inside the editor's box and the window,
 *  with this much room at the window's edges (the layer's own margin). */
const EDGE = 64;
const POLL_MS = 50;
const SETTLE_MAX_MS = 900;

/**
 * THE PAGE FOLLOWS OKURO: scroll the passage to the middle of its editor if
 * it is not in view, and resolve once the scroll has settled (the rect is the
 * same for three polls), so the blob flies to where the words END UP.
 * Reduced motion: an instant jump.
 */
export async function revealQuote(range: Range, editor: HTMLElement, alive: () => boolean = () => true): Promise<void> {
  const r = rectOf(range);
  if (!r) return;
  const box = editor.getBoundingClientRect();
  const top = Math.max(box.top, EDGE);
  const bottom = Math.min(box.bottom, window.innerHeight - EDGE);
  if (r.top >= top && r.bottom <= bottom) return;
  const start = range.startContainer;
  const el = start.nodeType === Node.ELEMENT_NODE ? (start as Element) : start.parentElement;
  if (!el || typeof el.scrollIntoView !== "function") return;
  const smooth = typeof window.matchMedia === "function" && !window.matchMedia(REDUCED).matches;
  el.scrollIntoView({ block: "center", inline: "nearest", behavior: smooth ? "smooth" : "auto" });
  if (!smooth) return;
  await new Promise<void>((resolve) => {
    const t0 = Date.now();
    let last = NaN;
    let same = 0;
    const tick = () => {
      const now = rectOf(range)?.top ?? NaN;
      same = now === last ? same + 1 : 0;
      last = now;
      if (!alive() || same >= 3 || Date.now() - t0 >= SETTLE_MAX_MS) return resolve();
      setTimeout(tick, POLL_MS);
    };
    tick();
  });
}
