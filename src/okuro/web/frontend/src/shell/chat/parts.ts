// SPDX-License-Identifier: Apache-2.0
/**
 * THE PAGE'S PARTS (owner, 2026-11-06: "I expect that visually okuro opens
 * every collapsed step on the UI and highlights it … static and dynamic
 * pages"), and two ways okuro goes to them:
 *
 *   - RESEARCH GUIDES IT (owner rule 2026-11-06: "the research within the
 *     chat needs to guide the blob where it looks"): the watch matches what a
 *     call reads to the parts of the page's FOCUS item (shell/chat/watch.ts) and
 *     okuro goes to those, in the order the research touches them. Reading
 *     the focus item walks NONE of its parts by itself;
 *   - A WALK, only when the model asks for it (`ui_walk` — "the walking just
 *     needs to be possible"): the active pane, part after part — Services,
 *     GPU, Health, the Inbox as much as a task. Its registered rows and cards
 *     (`useCopresenceTarget`) are parts too; what the watch already passed
 *     this turn is not passed again, and what the walk passes the watch does
 *     not walk again (shell/chat/watch.ts turn memory).
 *
 * The FOCUS item is the one item the page is about: the route's detail id
 * (`/work/tasks/<id>` is `task:<id>`, a flow, a service, a corpus — routes.ts
 * `resolveEntry` → `id`; its parts are the whole ACTIVE pane), or an editor
 * on screen that has the item open (`editor:note` showing `note:<id>`).
 *
 * WHAT — the item's PARTS, in page order:
 *   - DISCLOSURES: `<summary>`, and `[aria-expanded]` buttons that SAY they
 *     show or hide something (`aria-controls`, or expand / collapse / show /
 *     hide / details in their name). Never a popup (`aria-haspopup` —
 *     measured: all six on Notes are menus), never an action (measured: the
 *     task page's five rating stars carry aria-expanded — clicking one RATES
 *     the task), never chrome (the side panel). A collapsed one is OPENED as
 *     okuro reaches it: the only thing okuro ever clicks (`<details>` opens
 *     without a click);
 *   - HEADINGS (h2–h4): a document's sections;
 *   - inside an OPEN disclosure, its first items (`[data-okuro-part]`, rows,
 *     list items) — at most `MAX_REGION_ITEMS` each.
 *
 * HOW — one part per step, and nothing held. A step names its part by a
 * stable id (its label and which of that label it is); okuro's REACH asks this
 * module (`registerRevealer("part")`), which finds it in the live DOM right
 * then, opens it, and registers it as the target. Its arrival brings the next
 * part (`CoStep.then`), found after it in page order in the DOM as it is THEN:
 * a live page's new parts are picked up, a part a re-render closed is reopened
 * once. At most `MAX_PARTS` a walk, each part once per turn. What okuro
 * opened stays open (`KEEP_OPEN`): the user sees what okuro read.
 */
import { resolveEntry } from "../routes";
import { loadLastLocation, loadRemembered } from "../state";
import { coTargetRef, copresence, editorShowing, listTargets, registerRevealer, shown } from "./copresence";
import { markSeenThisTurn, watchedThisTurn } from "./watch";
import type { CoEvent, CoStep } from "./copresence-tools";

/** At most this many parts in one walk (~1.15 s each, measured: ~18 s at
 *  most — a long log never takes a minute). Disclosures (the steps) come
 *  first: a heading or an item is visited only while the budget still covers
 *  every disclosure after it (a 10-step task is all its steps, then cards). */
export const MAX_PARTS = 16;
/** At most this many items inside one open disclosure (a log's first lines). */
export const MAX_REGION_ITEMS = 3;
/** Parts okuro opened stay open when it is done (owner decision, 2026-11-06). */
export const KEEP_OPEN = true;

// ── what a part is ─────────────────────────────────────────────────────

/** A name that STARTS by saying it shows or hides ("Expand Step 2: Build"),
 *  or ends so ("Quality check passed — show detail"): a disclosure whatever
 *  the thing it shows is called — a step may be called "Build" or "Run". */
const VERB = /^(expand|collapse|show|hide)\b|[—–-]\s*(show|hide)\s+(the\s+)?details?$/i;
/** A name that mentions showing or hiding somewhere (weaker). */
const DISCLOSE = /\b(expand|collapse|show|hide|details?)\b/i;
/** A name that acts — never a disclosure, whatever its attributes. */
const ACTION =
  /\b(stars?|rate|rating|delete|remove|stop|cancel|retry|run|solve|approve|deny|reject|send|start|restart|install|enable|disable|submit|save|reset|kill|unload|apply|merge|push|deploy|build|archive|pin|unpin|copy|download|upload|edit|rename|continue)\b/i;
/** What it shows is the page's chrome, not the item ("Hide the side panel"). */
const CHROME = /^(the\s+)?(side\s*panel|sidebar|panel|menu|navigation|nav|filters?)\b/i;
/** Never a part: okuro's own marks, the chat, menus, the nav — nor a graph
 *  CANVAS or anything drawn on it. Its nodes are items with ids (pointed at by
 *  ui_point, found by the watch), never parts: reading the whole document
 *  (flow_designer_get) names every node, and the headings inside a node's
 *  markdown are the node's, not the page's. A walk scrolls to its parts, and
 *  a scroll moves a canvas under its viewport (shell/chat/canvas.ts). */
const NOT_A_PART =
  "nav, [role=navigation], [role=menu], [role=menubar], [role=toolbar], [role=tablist], [aria-hidden=true], .co-tagbox, .co-mark, [data-testid=chat-panel], .react-flow";
const CANDIDATES =
  "summary, [aria-expanded], h2, h3, h4, [data-okuro-part], [data-srow-title], tbody > tr, [role=listitem], li, article";
const ITEMS = "[data-okuro-part], [data-srow-title], tbody > tr, [role=listitem], li, article";
/** On the page walk a list is a region of its own: its first rows (the Inbox). */
const LISTS = "ul, ol, [role=list], tbody";

type Kind = "disclosure" | "heading" | "item";

/** The walk of the page itself (`ui_walk`): its scope is the active pane. */
export const PAGE = "page";
/** The watch's parts (`watchParts`): the active pane, every part — a budget
 *  is a walk's, and a part research reads is found wherever it is. */
export const WATCH = "watch";
/** At most this many parts are the watch's candidates. */
const MAX_WATCH_PARTS = 150;

/** A part as the DOM shows it right now. */
export interface Found {
  /** Stable across re-renders: the label and which of that label it is. */
  id: string;
  kind: Kind;
  label: string;
  el: HTMLElement;
  /** A disclosure that is closed. */
  collapsed: boolean;
  /** An item: the disclosure whose region it is in. */
  parent?: string;
  /** A row or card the page registered (`service:okuro-embed`). */
  key?: string;
  /** The ids research names it by: a card's `data-subtask-id`, a closed
   *  step's parts (`data-okuro-ids`, pipeline-view.tsx). */
  ids?: string[];
}

/** What a part is named by in research (see `Found.ids`). */
function idsOf(el: Element, kind: Kind): string[] | undefined {
  const out = (el.getAttribute("data-okuro-ids") ?? "").split(/\s+/).filter(Boolean);
  const sub = kind === "item" ? el.getAttribute("data-subtask-id") : null;
  if (sub && !out.includes(sub)) out.unshift(sub);
  return out.length ? out : undefined;
}

function textOf(el: Element): string {
  const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT, {
    acceptNode: (n) =>
      !n.textContent?.trim() || n.parentElement?.closest(".co-mark, svg, [aria-hidden=true]")
        ? NodeFilter.FILTER_REJECT
        : NodeFilter.FILTER_ACCEPT,
  });
  const out: string[] = [];
  for (let n = walker.nextNode(); n && out.length < 24; n = walker.nextNode()) out.push(n.textContent!.trim());
  return out.join(" ").replace(/\s+/g, " ").trim();
}

/** What a control calls itself: its aria-label, its title, its text. */
function nameOf(el: Element): string {
  return (el.getAttribute("aria-label") || el.getAttribute("title") || textOf(el)).replace(/\s+/g, " ").trim();
}

/**
 * A REAL DISCLOSURE — the only kind of control okuro opens. `<summary>` of a
 * `<details>`; or a button with `aria-expanded` that is not a popup, says it
 * shows or hides (or names what it controls), and names no action or chrome.
 */
export function isDisclosure(el: Element): boolean {
  if (el.tagName === "SUMMARY") return el.parentElement?.tagName === "DETAILS";
  if (!el.hasAttribute("aria-expanded")) return false;
  const popup = el.getAttribute("aria-haspopup");
  if (popup && popup !== "false") return false;
  const button = el.tagName === "BUTTON" || el.getAttribute("role") === "button";
  if (!button || el.closest(NOT_A_PART)) return false;
  const name = nameOf(el);
  if (!name) return false;
  if (VERB.test(name)) return !CHROME.test(disclosureLabel(el));
  // Without the verb, a name that acts is an action (measured: the task
  // page's rating stars carry aria-expanded — "1 star" … "5 stars").
  if (ACTION.test(name) || CHROME.test(name)) return false;
  return !!el.getAttribute("aria-controls") || DISCLOSE.test(name);
}

function collapsedOf(el: Element): boolean {
  if (el.tagName === "SUMMARY") return !(el.parentElement as HTMLDetailsElement).open;
  return el.getAttribute("aria-expanded") === "false";
}

/** A disclosure's name as a part: "Expand Step 2: Build" → "Step 2: Build";
 *  "Quality check passed — show detail" → "Quality check passed". */
function disclosureLabel(el: Element): string {
  return nameOf(el)
    .replace(/^(expand|collapse|show|hide)\b[:\s]*/i, "")
    .replace(/\s*[—–-]\s*(show|hide)\s+(the\s+)?details?$/i, "")
    .trim();
}

/** What an open disclosure shows: what it names (`aria-controls`), its
 *  `<details>`, else the siblings after it up to the next disclosure. */
function regionOf(toggle: Element): Element[] {
  const id = toggle.getAttribute("aria-controls");
  const named = id ? document.getElementById(id) : null;
  if (named) return [named];
  if (toggle.tagName === "SUMMARY") return [toggle.parentElement!];
  const out: Element[] = [];
  for (let s = toggle.nextElementSibling; s && out.length < 2; s = s.nextElementSibling) {
    if (isDisclosure(s) || s.querySelector("[aria-expanded], summary")) break;
    out.push(s);
  }
  return out;
}

const norm = (s: string) => s.toLowerCase().replace(/\s+/g, " ").trim();

/**
 * The parts inside `root`, in page order, as the DOM shows them NOW. Pure
 * over the DOM (no state): every step calls it again, so nothing is held.
 * `focus` is the walk's: its own item is not a part of itself, and on the
 * PAGE walk a list shows its first rows like an open disclosure does.
 */
export function scanParts(root: Element, focus?: string): Found[] {
  const found: Found[] = [];
  const uncapped = focus === WATCH;
  // The rows and cards the page registered (Services, GPU, Health …) are its
  // parts wherever they are — never its controls, editors, the watch's own
  // finds, or the item being read itself.
  const registeredHere = new Map<HTMLElement, { key: string; label?: string }>();
  for (const t of listTargets()) {
    if (/^(ui|editor|item|part):/.test(t.key) || t.key === focus || !root.contains(t.el)) continue;
    registeredHere.set(t.el, { key: t.key, label: t.label });
  }
  const nth = new Map<string, number>();
  const id = (label: string) => {
    const k = norm(label);
    const n = (nth.get(k) ?? 0) + 1;
    nth.set(k, n);
    return `${k}#${n}`;
  };
  // Open disclosures and what they show.
  const regions: { owner: string; els: Element[]; count: number }[] = [];
  const items: HTMLElement[] = [];
  const lists = new Map<Element, { count: number }>();
  /** The region `el` shows in: an open disclosure's, else (page walk) its list's. */
  const regionFor = (el: Element): { count: number; owner?: string } | undefined => {
    const r = regions.find((x) => x.els.some((e) => e.contains(el)));
    if (r || focus !== PAGE) return r;
    const list = el.parentElement?.closest(LISTS);
    if (!list || !root.contains(list)) return undefined;
    if (!lists.has(list)) lists.set(list, { count: 0 });
    return lists.get(list);
  };
  const all = new Set<HTMLElement>(root.querySelectorAll<HTMLElement>(CANDIDATES));
  for (const el of registeredHere.keys()) all.add(el);
  const ordered = [...all].sort((a, b) => (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1));
  for (const el of ordered) {
    if (el.closest(NOT_A_PART) || !shown(el)) continue;
    const reg = registeredHere.get(el);
    if (reg) {
      if (items.some((i) => i.contains(el))) continue;
      const label = (reg.label || el.getAttribute("aria-label") || textOf(el)).slice(0, 120);
      if (label.length < 2) continue;
      const region = regionFor(el);
      if (region && !uncapped && region.count >= MAX_REGION_ITEMS) continue;
      if (region) region.count += 1;
      items.push(el);
      found.push({ id: id(label), kind: "item", label, el, collapsed: false, key: reg.key, ...(region?.owner ? { parent: region.owner } : {}) });
      continue;
    }
    if (el.matches("summary, [aria-expanded]")) {
      if (!isDisclosure(el)) continue;
      const label = disclosureLabel(el);
      if (!label) continue;
      const ids = idsOf(el, "disclosure");
      const f: Found = { id: id(label), kind: "disclosure", label, el, collapsed: collapsedOf(el), ...(ids ? { ids } : {}) };
      found.push(f);
      if (!f.collapsed) regions.push({ owner: f.id, els: regionOf(el), count: 0 });
      continue;
    }
    if (/^H[2-4]$/.test(el.tagName)) {
      // A card's own title is the card: one part, not two — nor is a row's.
      if (el.closest("summary, [aria-expanded]") || items.some((i) => i.contains(el))) continue;
      if (focus === PAGE && root.contains(el.parentElement?.closest(LISTS) ?? null)) continue;
      const label = textOf(el);
      if (label.length >= 2 && label.length <= 120) found.push({ id: id(label), kind: "heading", label, el, collapsed: false });
      continue;
    }
    if (!el.matches(ITEMS) || items.some((i) => i.contains(el))) continue;
    const region = regionFor(el);
    const opted = el.hasAttribute("data-okuro-part");
    if (!region && !opted) continue;
    if (region && !uncapped && region.count >= MAX_REGION_ITEMS) continue;
    const label = (el.getAttribute("aria-label") || textOf(el)).slice(0, 120);
    if (label.length < 2) continue;
    if (region) region.count += 1;
    items.push(el);
    const ids = idsOf(el, "item");
    found.push({ id: id(label), kind: "item", label, el, collapsed: false, ...(region?.owner ? { parent: region.owner } : {}), ...(ids ? { ids } : {}) });
  }
  return found;
}

/** Open a closed disclosure — `<details>` by its flag, a button by a click.
 *  `isDisclosure` decided it is one; nothing else is ever clicked. */
function open(f: Found): void {
  if (f.el.tagName === "SUMMARY") (f.el.parentElement as HTMLDetailsElement).open = true;
  else if (isDisclosure(f.el) && collapsedOf(f.el)) f.el.click();
}

function close(f: Found): void {
  if (f.el.tagName === "SUMMARY") (f.el.parentElement as HTMLDetailsElement).open = false;
  else if (isDisclosure(f.el) && !collapsedOf(f.el)) f.el.click();
}

// ── the page's focus item ──────────────────────────────────────────────

/**
 * Where the parts of `key` are, when `key` is the page's FOCUS item (see the
 * header): the active pane for the route's detail id, the editor that has it
 * open. Null for anything else — a row in a list.
 */
export function focusScope(key: string): HTMLElement | null {
  if (key === PAGE || key === WATCH) return typeof document === "undefined" ? null : document.querySelector<HTMLElement>("#main-content");
  const at = key.indexOf(":");
  if (at < 1) return null;
  const id = key.slice(at + 1);
  const editor = editorShowing(key);
  if (editor) return editor;
  if (typeof window === "undefined") return null;
  const r = resolveEntry(window.location.pathname, loadRemembered(), window.location.search, loadLastLocation());
  return r.id && r.id === id ? document.querySelector<HTMLElement>("#main-content") : null;
}

/** The page's FOCUS id (the route's detail id: `/work/tasks/<id>` → `<id>`).
 *  A call that names it is about the page's item, and the item's parts are
 *  what it reads (watch.ts). Null on an overview page. */
export function pageFocusId(): string | null {
  if (typeof window === "undefined") return null;
  const r = resolveEntry(window.location.pathname, loadRemembered(), window.location.search, loadLastLocation());
  return r.id || null;
}

/** A part as the watch's candidate: its step key and what names it. */
export interface WatchPart {
  key: string;
  label: string;
  el: HTMLElement;
  ids?: string[];
}

/**
 * The active pane's parts as the watch's candidates (shell/chat/watch.ts):
 * disclosures — a closed one too, its label is shown —, headings, cards,
 * the rows of an open part. Not the rows the page registered (the watch has
 * those). A part's step key (`part:@<stable id>`) is reached like a walk's
 * (`revealPart`): found again in the live page, opened if closed — the only
 * click — and registered as the target.
 */
export function watchParts(): WatchPart[] {
  const root = focusScope(WATCH);
  if (!root) return [];
  ensureRevealer();
  const out: WatchPart[] = [];
  for (const f of scanParts(root, WATCH)) {
    if (f.key) continue;
    if (out.length >= MAX_WATCH_PARTS) break;
    const key = `part:@${f.id}`;
    byKey.set(key, { focus: WATCH, id: f.id, ...(f.parent ? { parent: f.parent } : {}) });
    out.push({ key, label: f.label, el: f.el, ...(f.ids ? { ids: f.ids } : {}) });
  }
  return out;
}

// ── the walk ───────────────────────────────────────────────────────────

/** The parts okuro has visited this turn (by stable id). */
const visitedThisTurn = new Set<string>();
/** A step's key → its part, decided when okuro is about to go there. */
const byKey = new Map<string, { focus: string; id?: string; parent?: string }>();
/** Disclosures okuro read OPEN this turn (open already, or opened by it),
 *  and those a re-render closed that okuro opened again (once each). */
const openedThisTurn = new Set<string>();
const reopened = new Set<string>();
/** What okuro opened (closed again at the end when `KEEP_OPEN` is off). */
const openedByOkuro: { id: string; focus: string }[] = [];
/**
 * Parts whose OPENING HID THE REST of the item — measured: the task page's
 * "Expand prompt" gives the prompt the whole column and the steps' scroller
 * drops to 0 px. okuro closes such a part again before it picks the next one
 * (the one exception to `KEEP_OPEN`), or the rest could not be read.
 */
const eclipsing: { id: string; focus: string }[] = [];
const registered = new Map<string, () => void>();
let seq = 0;
/** While okuro is at a part: its element is checked every FRESH_MS and found
 *  again by id if a re-render replaced it (one check, no observer). */
const FRESH_MS = 200;
let fresh: ReturnType<typeof setInterval> | null = null;

/** The walk of this turn: whose parts, how many left, the last one visited. */
let walk: { focus: string; left: number; last: string | null; done: boolean } | null = null;

/** The next step of the walk. WHICH part it is, is decided when okuro is
 *  about to go there (`revealPart`), in the page as it is then. */
function nextPart(): CoStep[] {
  if (!walk || walk.done) return [];
  const key = `part:${++seq}`;
  byKey.set(key, { focus: walk.focus });
  return [{ key, state: "read", mark: "read", then: nextPart }];
}

/** The watch passed this part this turn: its registered key, or a target of
 *  the watch's own finds (`item:`) on the very same element. */
function watched(f: Found): boolean {
  if (f.key && watchedThisTurn(f.key)) return true;
  if (watchedThisTurn(`part:@${f.id}`)) return true;
  return listTargets().some((t) => t.el === f.el && !!watchedThisTurn(t.key));
}

/** The first part after the last one okuro visited, in page order, that it
 *  has not visited this turn (by id — never a held element) — a heading or
 *  an item only while the budget still covers the disclosures after it. */
function following(found: Found[]): Found | undefined {
  const from = walk?.last ? found.findIndex((f) => f.id === walk!.last) : -1;
  const left = walk?.left ?? 0;
  for (let i = from + 1; i < found.length; i++) {
    const f = found[i]!;
    if (visitedThisTurn.has(f.id)) continue;
    if (f.kind === "disclosure") return f;
    const disclosuresAfter = found.slice(i + 1).filter((x) => x.kind === "disclosure" && !visitedThisTurn.has(x.id)).length;
    if (left - 1 >= disclosuresAfter) return f;
  }
  return undefined;
}

function finish(): void {
  if (walk) walk.done = true;
  if (!KEEP_OPEN) {
    for (const o of openedByOkuro.splice(0)) {
      const root = focusScope(o.focus);
      const f = root ? scanParts(root, o.focus).find((x) => x.id === o.id) : undefined;
      if (f) close(f);
    }
  }
}

/** Close again the parts whose opening hid the rest. True when one was. */
function closeEclipsing(): boolean {
  if (!eclipsing.length) return false;
  for (const e of eclipsing.splice(0)) {
    const root = focusScope(e.focus);
    const f = root ? scanParts(root, e.focus).find((x) => x.id === e.id) : undefined;
    openedThisTurn.delete(e.id);
    if (f && !f.collapsed) close(f);
  }
  return true;
}

/** Close what hid the rest, then decide this step's part. Null: the walk is over. */
async function pick(who: { focus: string; id?: string; parent?: string }, root: HTMLElement): Promise<Found | null> {
  let moved = closeEclipsing();
  // A re-render closed what okuro had opened (a poll redrew it): open it
  // again, once — its parts are still to be read.
  for (const f of scanParts(root, who.focus)) {
    if (!f.collapsed || !openedThisTurn.has(f.id) || reopened.has(f.id)) continue;
    reopened.add(f.id);
    open(f);
    moved = true;
  }
  if (moved) await frame();
  const found = walk ? scanParts(root, walk.focus) : [];
  // What the watch already passed this turn is not passed again.
  for (const f of found) if (watched(f)) visitedThisTurn.add(f.id);
  const next = walk && walk.left > 0 ? following(found) : undefined;
  if (!walk || !next) {
    finish();
    return null;
  }
  walk.left -= 1;
  walk.last = next.id;
  visitedThisTurn.add(next.id);
  // …and what the walk passes, the watch does not walk again.
  for (const t of listTargets()) if (t.el === next.el) markSeenThisTurn(t.key);
  markSeenThisTurn(`part:@${next.id}`);
  who.id = next.id;
  who.parent = next.parent;
  return next;
}

/**
 * Every stream event the store handles: the user's next message starts a new
 * turn; a later tool event of the same turn resumes a walk that ran out of
 * parts when the page has grown one (a live run), within its budget.
 */
export function partsOn(event: CoEvent): CoStep[] {
  if (event.type === "user_echo") {
    visitedThisTurn.clear();
    reopened.clear();
    openedThisTurn.clear();
    eclipsing.splice(0);
    walk = null;
    return [];
  }
  if (event.type === "ui_walk") {
    // The model asks okuro to walk the page. A walk already going over this
    // pane (the item's own) covers it.
    if (walk && !walk.done) return [];
    if (!focusScope(PAGE)) return [];
    ensureRevealer();
    walk = { focus: PAGE, left: MAX_PARTS, last: null, done: false };
    return nextPart();
  }
  if (event.type !== "tool_call_done" || !walk?.done || walk.left <= 0) return [];
  const root = focusScope(walk.focus);
  if (!root || !following(scanParts(root, walk.focus))) return [];
  walk.done = false;
  return nextPart();
}

const frame = () => new Promise<void>((r) => (typeof requestAnimationFrame === "function" ? requestAnimationFrame(() => r()) : setTimeout(r, 16)));

/**
 * REACH for a part (registered on first use): decide or find it in the DOM as
 * it is now, open it, register it as the step's target. A part whose region a
 * re-render closed is reopened once; one whose opening hid the rest is
 * remembered, to close before the next part.
 */
export async function revealPart(n: string): Promise<boolean> {
  const key = `part:${n}`;
  const who = byKey.get(key);
  if (!who) return false;
  const root = focusScope(who.focus);
  if (!root) return false;
  let f: Found | undefined;
  if (!who.id) f = (await pick(who, root)) ?? undefined;
  else {
    // A part research reads (watch.ts): what hid the rest is given back first.
    if (closeEclipsing()) await frame();
    f = scanParts(root, who.focus).find((x) => x.id === who.id);
    if (!f && who.parent && !reopened.has(who.parent)) {
      const parent = scanParts(root, who.focus).find((x) => x.id === who.parent);
      if (parent?.collapsed) {
        reopened.add(who.parent);
        open(parent);
        await frame();
        f = scanParts(root, who.focus).find((x) => x.id === who.id);
      }
    }
  }
  if (!f) return false;
  let hidesTheRest = false;
  if (f.collapsed) {
    const before = scanParts(root, who.focus).map((x) => x.id);
    open(f);
    if (!KEEP_OPEN) openedByOkuro.push({ id: f.id, focus: who.focus });
    await frame();
    const after = scanParts(root, who.focus);
    hidesTheRest = before.some((id) => id !== f!.id && !after.some((x) => x.id === id));
    if (hidesTheRest) eclipsing.push({ id: f.id, focus: who.focus });
    f = after.find((x) => x.id === who.id) ?? f;
  }
  if (f.kind === "disclosure" && !hidesTheRest) openedThisTurn.add(f.id);
  register(key, f.label, f.el);
  pending = key;
  // A re-render while okuro is here replaces the element: find it again.
  if (fresh) clearInterval(fresh);
  let el = f.el;
  fresh = setInterval(() => {
    // Until okuro leaves the part (the next step, or home).
    if (copresence.get().at === key) pending = null; // landed
    else if (!reaching(key)) {
      clearInterval(fresh!);
      fresh = null;
      return;
    }
    if (el.isConnected) return;
    const again = scanParts(focusScope(who.focus) ?? document.body, who.focus).find((x) => x.id === who.id);
    if (again) register(key, again.label, (el = again.el));
  }, FRESH_MS);
  return true;
}

/** okuro is on its way to `key` (revealed, not landed yet). */
let pending: string | null = null;
const reaching = (key: string) => pending === key;

function register(key: string, label: string, el: HTMLElement): void {
  registered.get(key)?.();
  registered.set(key, coTargetRef(key, label)(el));
}

/** Registered on first use, never at module load: copresence.ts imports this
 *  module, so at load time its revealer table may not exist yet. */
let revealerOff: (() => void) | null = null;
function ensureRevealer(): void {
  if (!revealerOff) revealerOff = registerRevealer("part", revealPart);
}

/** Tests only. */
export function _resetParts(): void {
  visitedThisTurn.clear();
  byKey.clear();
  reopened.clear();
  openedByOkuro.splice(0);
  openedThisTurn.clear();
  eclipsing.splice(0);
  for (const off of registered.values()) off();
  registered.clear();
  walk = null;
  if (fresh) clearInterval(fresh);
  fresh = null;
  pending = null;
  revealerOff?.();
  revealerOff = null;
}
