// SPDX-License-Identifier: Apache-2.0
/**
 * OKURO WATCHES WHAT IT RESEARCHES (owner, 2026-11-06): "If I'm asking
 * anything about an item on the page … it should go to the page and highlight
 * the items that fit what is researched. Users see what okuro is watching."
 *
 * The tool table (copresence-tools.ts `CO_TOOLS`) knows a few dozen tools by
 * the exact ids they carry. Every OTHER read — the machine's state on
 * Services, memory, the codebase, the web — names things too: in its
 * arguments when it starts, in its result when it is done. The watch reads
 * those NAMES and finds the items on the page they name:
 *
 *   one item named   → okuro goes there and marks it read
 *   several named    → a walk over them, marked seen, at most `MAX_SEEN`
 *   ONCE PER TURN (owner, 2026-11-06: "watch every item only once instead of
 *   a loop"): a walk passes only items it has not passed this turn; a single
 *   read skips an item already READ this turn — one walked past may still get
 *   its one read. The turn ends at the user's next message (`user_echo`).
 *   A WATCH STEP NEVER OPENS ANOTHER PAGE (owner rule: only ONE item okuro
 *   reads, writes, asks about or shows may) — it visits what is on screen.
 *
 * Reads only: a call whose tier is not `read` is not research (a note being
 * written, a memory being saved). Tools the table knows stay the table's;
 * okuro's own page tools (ui_context, ui_point …) are not research either.
 *
 * THREE PARTS, each replaceable:
 *   namesIn(value)   pure — what a call's arguments or result name
 *   Matcher          pure — those names × the page's items → the items named.
 *                    `lexicalMatch` is the one in use; a meaning-based one can
 *                    replace or extend it (`setMatcher`).
 *   pageItems()      DOM  — the items the ACTIVE pane shows: rows a page
 *                    registered (`useCopresenceTarget`, with their ids) and
 *                    what one bounded scan finds (shared rows, table rows,
 *                    list items, cards with a readable label). On demand
 *                    only — at a tool event, at a send — never an observer.
 *   watchParts()     DOM  — the PARTS of the page (parts.ts): its steps,
 *                    sections, cards — a closed one too. Only for a call
 *                    ABOUT the page's item (owner rule 2026-11-06: "the
 *                    research within the chat needs to guide the blob where
 *                    it looks"): one whose arguments name the page's focus
 *                    id (`orchestrator_inspect(task_id=<this task>)`), or
 *                    one whose id argument IS a part's id
 *                    (`read_role_handover(subtask_id="4.1")`). The tool
 *                    table's own calls reach them too: the table goes to
 *                    the task, the watch to the steps its result reads.
 *
 * PRECISION FIRST — a wrong highlight is worse than none:
 *   - a label matches a name as WHOLE WORDS, and `okuro-orchestrator` is ONE
 *     word: it never matches the row `okuro`;
 *   - a ONE-word plain label ("caddy") matches only a name that IS that
 *     label — never a word inside a sentence; a label of two or more words
 *     ("Weekly review") also inside a short query the model picked
 *     ("weekly review action items"), never inside a result's prose;
 *   - a ONE-word plain label ("Northwind", a first name) is named only by a
 *     whole argument value the model picked — or, anywhere, by the item's
 *     registered id. Measured on the store's real research events: words in
 *     results and long arguments name one-word things by accident (repo
 *     paths ending in a project's slug lit the note named after the project
 *     61 times; a list of lens tabs lit a person; a report's code span);
 *   - inside free text only a label of 3+ words (12+ characters) is found;
 *   - a name that two items share as their label matches neither;
 *   - an ID FIRST: a part named by ids (a card's subtask id) matches only an
 *     id FIELD's value (`subtask_id`, a result's `"id"`, the event's
 *     `result_ids`) — never a word of prose ("section 4.1"), never its label.
 */
import { bareToolName } from "./action-router";
import { inSight } from "./canvas";
import { coTargetRef, listTargets, shown } from "./copresence";
import { CO_TOOLS, MAX_SEEN, OK_OUTCOMES, type CoEvent, type CoStep } from "./copresence-tools";
import { pageFocusId, watchParts } from "./parts";

// ── the shapes ─────────────────────────────────────────────────────────

/** An item on the page, as a matcher sees it. */
export interface WatchItem {
  /** The store's target key: `service:<name>`, `note:<id>`, `item:<label>`. */
  key: string;
  /** What the page calls it. */
  label: string;
  /** Its own id, when a page registered it (`note:<id>` → `<id>`). */
  id?: string;
  /** The other names tools use for it, matched like the label (a card's
   *  "GPU0" and model — `useCopresenceTarget(key, label, aliases)`). */
  aliases?: readonly string[];
  /** A part's ids (a step card's subtask id): matched to id fields only, and
   *  then its label is not (parts.ts `Found.ids`). */
  ids?: readonly string[];
}

/** What one call is about: its names, and the text they came from. */
export interface About {
  /** Discrete names: argument values, name/title/id fields, quoted spans,
   *  table cells, compound identifiers — in the order they came, capped. */
  names: string[];
  /** The text the names were read from (for long labels), capped. */
  text: string;
  /** The names the MODEL picked: whole argument values (never a span of a
   *  long argument, never a result's words). Absent = all of `names`. */
  picked?: string[];
  /** The values of id FIELDS (`id`, `ids`, `*_id`, `*_ids`), in order. */
  ids?: string[];
}

/**
 * The swappable part: what a call is about × the page's items → the keys of
 * the items it names, first-named first. Pure. A meaning-based matcher can
 * replace this one or wrap it (`setMatcher`).
 */
export type Matcher = (about: About, items: readonly WatchItem[]) => string[];

/** At most this many names are read from one argument set or result. */
export const MAX_NAMES = 200;
/** At most this many items are read from the page. */
export const MAX_ITEMS = 60;
/** A string longer than this is text, not a name. */
const NAME_CHARS = 80;
/** A label longer than this is a paragraph, not an item's name. */
const LABEL_CHARS = 120;
/** How much of a result's text is read. */
const TEXT_CHARS = 20_000;

// ── names ──────────────────────────────────────────────────────────────

/** JSON keys whose string value IS a name (`person_id`, `service_name` too). */
const NAME_KEY =
  /^(name|names|title|label|id|ids|key|slug|service|services|unit|units|container|containers|model|models|project|host|gpu|file|filename|person|note|flow|task)$|_(id|ids|name|names|slug|title)$/i;
/** Quoted spans in text: `code`, **bold**, "double", “curly”. */
const SPAN = /`([^`\n]{2,80})`|\*\*([^*\n]{2,80})\*\*|"([^"\n]{2,80})"|“([^”\n]{2,80})”/g;
/** A run of identifier characters. */
const IDENT = /[\p{L}\p{N}][\p{L}\p{N}_.:/-]*[\p{L}\p{N}]/gu;
/** An identifier that is one thing, not a word: it joins parts. */
const JOINED = /[-_./]|\p{L}\p{N}|\p{N}\p{L}/u;
/** A JSON name field, read textually from a result cut at its size cap. */
const FIELD = /"(?:name|title|label|id|service|unit|container|slug)"\s*:\s*"([^"\n]{1,80})"/g;
/** A key whose value is an ID (`id`, `subtask_id`, `ids`). */
const ID_KEY = /(^|_)ids?$/i;
/** An id field, read textually from JSON cut at its size cap. */
const ID_FIELD = /"(id|ids|[A-Za-z0-9]+_ids?)"\s*:\s*"([^"\n]{1,80})"/g;

/**
 * The names a tool call's ARGUMENTS or RESULT carry (see `About`). Pure.
 * Every argument string is a name the model chose; in a result only a name
 * field's value is (a status word is not an item's name), plus what the text
 * marks out. A result arrives as text: JSON text is read as JSON.
 */
export function namesIn(value: unknown, from: "args" | "result"): About {
  const names: string[] = [];
  const picked: string[] = [];
  const ids: string[] = [];
  const addId = (raw: unknown) => {
    if (typeof raw !== "string") return;
    const v = raw.trim();
    if (v.length >= 1 && v.length <= NAME_CHARS && !ids.includes(v) && ids.length < MAX_NAMES) ids.push(v);
  };
  const seen = new Set<string>();
  const texts: string[] = [];
  let textLen = 0;
  const add = (raw: string) => {
    const n = raw.replace(/\s+/g, " ").trim();
    if (n.length < 2 || n.length > NAME_CHARS || seen.has(n) || names.length >= MAX_NAMES) return;
    seen.add(n);
    names.push(n);
  };
  const scan = (text: string) => {
    const t = text.slice(0, TEXT_CHARS - textLen);
    if (!t) return;
    textLen += t.length;
    texts.push(t);
    // Every kind of name, IN TEXT ORDER — read kind by kind, the cap filled
    // with a long memory's spans before its identifiers (measured: a result
    // naming okuro-health-watch five times named nothing on Services).
    const found: [number, string][] = [];
    // JSON cut at the size cap: its name fields, never every quoted string.
    const json = /^\s*[[{]/.test(t);
    for (const m of t.matchAll(FIELD)) found.push([m.index, m[1]!]);
    if (json) for (const m of t.matchAll(ID_FIELD)) addId(m[2]);
    if (!json) for (const m of t.matchAll(SPAN)) found.push([m.index, m[1] ?? m[2] ?? m[3] ?? m[4] ?? ""]);
    let at = 0;
    for (const line of t.split("\n")) {
      if (/^\s*\|/.test(line) && !/^\s*\|[\s|:-]+\|?\s*$/.test(line)) {
        for (const cell of line.split("|")) found.push([at, cell]);
      }
      at += line.length + 1;
    }
    for (const m of t.matchAll(IDENT)) {
      const w = m[0];
      if (w.length < 3 || !JOINED.test(w)) continue;
      found.push([m.index, w]);
      // a path names its last part too (`src/okuro/x.py` → `x.py`)
      if (w.includes("/")) found.push([m.index, w.slice(w.lastIndexOf("/") + 1)]);
    }
    found.sort((a, b) => a[0] - b[0]);
    for (const [, n] of found) add(n);
  };
  const walk = (v: unknown, depth: number, named: boolean) => {
    if (depth > 6 || names.length >= MAX_NAMES) return;
    if (typeof v === "string") {
      const s = v.trim();
      if ((s.startsWith("{") || s.startsWith("[")) && depth === 0) {
        try {
          walk(JSON.parse(s), depth + 1, false);
          return;
        } catch {
          // cut at the event's size cap: read it as text
        }
      }
      if (from === "args" || named || depth === 0) add(s);
      if (from === "args" && s.length <= NAME_CHARS) picked.push(s);
      scan(s);
      return;
    }
    if (Array.isArray(v)) {
      for (const x of v) walk(x, depth + 1, named);
      return;
    }
    if (v && typeof v === "object") {
      for (const [k, x] of Object.entries(v as Record<string, unknown>)) {
        if (ID_KEY.test(k)) for (const y of Array.isArray(x) ? x : [x]) addId(y);
        // A numbered thing is named by its kind and number, the way tools
        // name it: {"gpu_id": 0} names "gpu0" (sysinfo calls it GPU0).
        // Only an id-like key (`gpu_id`) or a name key (`gpu`) — never `limit`.
        const base = k.replace(/[_-]?(id|index|idx|num|number|no)$/i, "");
        const numbered = base !== k || NAME_KEY.test(k);
        if (numbered && typeof x === "number" && Number.isInteger(x) && x >= 0 && x < 10_000 && /^[a-z]{2,}$/i.test(base)) {
          add(`${base}${x}`);
          if (from === "args") picked.push(`${base}${x}`);
        }
        walk(x, depth + 1, NAME_KEY.test(k));
      }
    }
  };
  walk(value, 0, false);
  return { names, text: texts.join("\n"), picked, ids };
}

// ── the lexical matcher ────────────────────────────────────────────────

/** Words for comparing: lower case, accents off, `_` = `-`, wrapping quotes
 *  and punctuation off. A word keeps its inner `-` `.` `/`, so
 *  "okuro-orchestrator" is ONE word and "okuro_orchestrator" the same one. */
export function wordsOf(text: string): string[] {
  return text
    .normalize("NFKD")
    .replace(/[̀-ͯ]/g, "")
    .toLowerCase()
    .replace(/[`*"“”‘’'()[\]{}<>|,;!?…]+/g, " ")
    .split(/\s+/)
    .map((w) => w.replace(/_+/g, "-").replace(/^[^\p{L}\p{N}]+|[^\p{L}\p{N}]+$/gu, ""))
    .filter(Boolean);
}

/** A unit suffix a name may carry and the page's label not
 *  (`okuro-orchestrator.service`). Units only: `okuro.db` is never `okuro`. */
const EXT = /\.(service|socket|timer|target|mount|path|scope|slice)$/;
/** Words that name a control or a state, never an item. */
const STOP = new Set([
  "new", "all", "none", "more", "less", "open", "close", "edit", "delete", "save", "cancel",
  "search", "loading", "today", "yesterday", "untitled", "empty", "settings", "back", "next",
  "active", "inactive", "running", "stopped", "failed", "enabled", "disabled", "yes", "no",
]);

/** The label's words, or null when it cannot name an item on its own. */
function labelWords(label: string): string[] | null {
  const w = wordsOf(label);
  const joined = w.join(" ");
  if (joined.length < 3 || /^[\p{N}\s.:/-]+$/u.test(joined)) return null;
  if (w.length === 1 && STOP.has(w[0]!)) return null;
  return w;
}

/** The forms a name may take: as written, and without a unit suffix. */
function forms(words: string[]): string[] {
  const out = [words.join(" ")];
  const last = words[words.length - 1];
  if (last && EXT.test(last)) {
    const cut = [...words.slice(0, -1), last.replace(EXT, "")].filter(Boolean);
    if (cut.length) out.push(cut.join(" "));
  }
  return out;
}

/** One plain word: no `-` `_` `.` `/`, no letters run into digits. */
function oneWord(words: string[]): boolean {
  return words.length === 1 && !JOINED.test(words[0]!);
}

/** Labels long enough to be found inside a sentence. */
function findableInText(words: string[]): boolean {
  return words.length >= 3 && words.join(" ").length >= 12;
}

/** Index of `needle` as a whole-word run inside `hay`, or -1. */
function runAt(hay: string[], needle: string[], from = 0): number {
  outer: for (let i = from; i + needle.length <= hay.length; i++) {
    for (let j = 0; j < needle.length; j++) if (hay[i + j] !== needle[j]) continue outer;
    return i;
  }
  return -1;
}

/**
 * THE LEXICAL MATCHER — see the header's PRECISION FIRST. Exact names first,
 * in the order the call named them (an id beats a label); then long labels
 * found inside the text.
 */
export const lexicalMatch: Matcher = (about, items) => {
  const picked = about.picked ? new Set(about.picked.map((n) => wordsOf(n).join(" "))) : null;
  const byLabel = new Map<string, WatchItem[]>();
  const oneWordLabels = new Set<string>();
  const byId = new Map<string, WatchItem[]>();
  const long: { item: WatchItem; words: string[] }[] = [];
  const byPartId = new Map<string, WatchItem[]>();
  for (const item of items) {
    if (item.id && item.id.length >= 3 && !/^\d{1,3}$/.test(item.id)) {
      byId.set(item.id, [...(byId.get(item.id) ?? []), item]);
    }
    if (item.ids?.length) {
      // Named by ids: only an id field names it, never its label.
      for (const pid of item.ids) byPartId.set(pid, [...(byPartId.get(pid) ?? []), item]);
      continue;
    }
    // The label and every alias: the same whole-word rules for each.
    for (const name of [item.label, ...(item.aliases ?? [])]) {
      const w = labelWords(name);
      if (!w) continue;
      const f = w.join(" ");
      byLabel.set(f, [...(byLabel.get(f) ?? []), item]);
      if (oneWord(w)) oneWordLabels.add(f);
      if (findableInText(w)) long.push({ item, words: w });
    }
  }
  const out: string[] = [];
  const add = (it: WatchItem) => {
    if (!out.includes(it.key)) out.push(it.key);
  };
  // IDs FIRST, in the order the call names them; one carried by two parts
  // names neither.
  for (const pid of about.ids ?? []) {
    const hits = byPartId.get(pid);
    if (hits && new Set(hits.map((h) => h.key)).size === 1) add(hits[0]!);
  }
  for (const name of about.names) {
    const ids = byId.get(name.trim());
    if (ids) {
      if (ids.length === 1) add(ids[0]!);
      continue;
    }
    for (const f of forms(wordsOf(name))) {
      const hits = byLabel.get(f);
      if (!hits) continue;
      if (picked && oneWordLabels.has(f) && !picked.has(f)) break;
      // Two items share this label: naming it names neither.
      if (new Set(hits.map((h) => h.key)).size === 1) add(hits[0]!);
      break;
    }
  }
  // A label of two or more words inside a short query the model picked
  // ("Ada Lovelace northwind" names the person "Ada Lovelace"): whole words, the
  // longest label wins, a label two items share names neither.
  const multi = items.length && about.picked?.length ? items : [];
  for (const name of about.picked ?? []) {
    const hay = wordsOf(name);
    const found: { item: WatchItem; at: number; len: number }[] = [];
    for (const item of multi) {
      if (item.ids?.length) continue;
      for (const label of [item.label, ...(item.aliases ?? [])]) {
        const w = labelWords(label);
        if (!w || w.length < 2 || w.length >= hay.length) continue;
        const at = runAt(hay, w);
        if (at >= 0) found.push({ item, at, len: w.length });
      }
    }
    for (const a of found) {
      const shadowed = found.some((b) => b !== a && b.len > a.len && b.at <= a.at && a.at + a.len <= b.at + b.len);
      const shared = found.some((b) => b.item.key !== a.item.key && b.len === a.len && b.at === a.at);
      if (!shadowed && !shared) add(a.item);
    }
  }
  if (long.length && about.text) {
    const hay = wordsOf(about.text);
    // The longest label wins where two overlap ("Q4 plan review" over "Q4 plan").
    const found: { item: WatchItem; at: number; len: number }[] = [];
    for (const { item, words } of long) {
      const at = runAt(hay, words);
      if (at >= 0) found.push({ item, at, len: words.length });
    }
    const kept = found.filter(
      (a) => !found.some((b) => b !== a && b.len > a.len && b.at <= a.at && a.at + a.len <= b.at + b.len),
    );
    for (const { item } of kept.sort((a, b) => a.at - b.at)) add(item);
  }
  return out;
};

let matcher: Matcher = lexicalMatch;

/** Replace the matcher (a meaning-based one, or one that extends this). */
export function setMatcher(next: Matcher | null): void {
  matcher = next ?? lexicalMatch;
}

// ── the steps ──────────────────────────────────────────────────────────

/** okuro's own page and housekeeping tools: what they name is not research
 *  (ui_context's result IS the page; bootstrap's is everything). */
const NOT_RESEARCH = new Set([
  "ui_context", "ui_point", "ui_walk", "ui_guide", "ui_stream", "ui_manual", "bootstrap", "bootstrap_project", "session_report",
  "log_progress", "write_memory", "capture_thought",
]);

type Seen = "seen" | "read";

/** What okuro has watched THIS TURN: item key → walked past, or read. */
const turn = new Map<string, Seen>();

/** call id → whether it is a read, whether it is ABOUT the page's item, and
 *  what this call marked in the turn (with the mark it had before), so a
 *  failed call can give it back. */
const calls = new Map<string, { read: boolean; about: boolean; marked: Map<string, Seen | undefined> }>();

/** Where a call's candidates come from (injectable for tests). */
export interface WatchSources {
  /** The page's items (registered rows, scanned rows). */
  items: () => readonly WatchItem[];
  /** The page's parts (parts.ts `watchParts`). */
  parts?: () => readonly WatchItem[];
  /** The page's focus id (parts.ts `pageFocusId`). */
  focus?: () => string | null;
}

/** A call's start or done → the items on the page it names, as steps. The
 *  user's next message (`user_echo`) starts a new turn. */
export function watchStepsFor(event: CoEvent, from: WatchSources | (() => readonly WatchItem[]), match: Matcher = matcher): CoStep[] {
  const src: WatchSources = typeof from === "function" ? { items: from } : from;
  if (event.type === "user_echo") {
    turn.clear();
    return [];
  }
  const start = event.type === "tool_call_start";
  if ((!start && event.type !== "tool_call_done") || !event.call_id) return [];
  const tool = bareToolName(event.tool_name);
  if (!tool || NOT_RESEARCH.has(tool)) return [];
  // The tool table goes to the items its calls name (copresence-tools.ts);
  // the watch adds only the PARTS a call about the page's item reads.
  const table = !!CO_TOOLS[tool];
  let call = calls.get(event.call_id);
  const args = start ? namesIn(event.args ?? {}, "args") : null;
  if (start) {
    const focus = src.focus?.() ?? null;
    const about = !!focus && !!args && (args.picked ?? args.names).includes(focus);
    call = { read: (event.tier ?? "read") === "read", about, marked: new Map() };
    calls.set(event.call_id, call);
    // A long session never grows this past a few hundred calls.
    if (calls.size > 200) calls.delete(calls.keys().next().value!);
  } else {
    calls.delete(event.call_id);
    if (!OK_OUTCOMES.has(String(event.outcome ?? ""))) return [];
  }
  if (!call?.read) return [];
  const about = args ?? namesIn(event.result, "result");
  for (const id of event.result_ids ?? []) if (!about.ids!.includes(id)) about.ids!.push(id);
  if (!about.names.length && !about.text && !about.ids?.length) return [];
  // The parts: all of them for a call about the page's item; otherwise only
  // a part an id ARGUMENT names exactly (`subtask_id: "4.1"`).
  let parts: readonly WatchItem[] = [];
  if (src.parts && call.about) parts = src.parts();
  else if (src.parts && start && about.ids?.length) parts = src.parts().filter((p) => p.ids?.some((id) => about.ids!.includes(id)));
  // A table call reaches parts only: none here, nothing for the watch.
  if (table && !parts.length) return [];
  const own = table ? [] : src.items();
  // A part the page also lists as an item is that item.
  const els = new Set(own.map((i) => (i as Partial<PageItem>).el).filter(Boolean));
  const candidates = [...own, ...parts.filter((p) => !els.has((p as Partial<PageItem>).el))];
  // Single or walk is the CALL's: a result naming four items is a walk even
  // when three of them were passed already this turn.
  const keys = match(about, candidates);
  const mark = (key: string, as: Seen) => {
    if (!call.marked.has(key)) call.marked.set(key, turn.get(key));
    turn.set(key, as);
  };
  if (keys.length === 1) {
    const key = keys[0]!;
    if (turn.get(key) === "read") return [];
    mark(key, "read");
    return [{ key, state: "read", mark: "read" }];
  }
  // Marked only what is returned, so items the cap cut can come later.
  const walk = keys.filter((k) => !turn.has(k)).slice(0, MAX_SEEN);
  for (const k of walk) mark(k, "seen");
  return walk.map((key) => ({ key, state: "read", mark: "seen" }));
}

/** What okuro has watched of `key` this turn (the page walk reads it too). */
export function watchedThisTurn(key: string): Seen | undefined {
  return turn.get(key);
}

/** The page walk passed `key` (shell/chat/parts.ts): a walk of the watch
 *  does not pass it again this turn; one read of it still may. */
export function markSeenThisTurn(key: string): void {
  if (!turn.has(key)) turn.set(key, "seen");
}

/**
 * The tool table's reads (copresence-tools CO_TOOLS) keep the same turn: true
 * the first time an item is read this turn, false after — okuro does not jump
 * to an item it has already read (the owner saw it land on a task's title
 * twice). The turn ends at the user's next message.
 */
export function firstReadThisTurn(key: string): boolean {
  if (turn.get(key) === "read") return false;
  turn.set(key, "read");
  return true;
}

/**
 * A watched call FAILED (refused, errored) and the store dropped the steps of
 * it okuro had not reached (copresence.ts): those items were not watched, so
 * the turn forgets them — the call's retry visits them. What okuro reached
 * stays watched. Call before the done itself reaches `watchSteps`.
 */
export function forgetWatched(callId: string, keys: readonly string[]): void {
  const call = calls.get(callId);
  if (!call) return;
  for (const key of keys) {
    if (!call.marked.has(key)) continue;
    const before = call.marked.get(key);
    if (before) turn.set(key, before);
    else turn.delete(key);
    call.marked.delete(key);
  }
}

/** The store's hook (copresence.ts handle): the steps for one stream event. */
export function watchSteps(event: CoEvent): CoStep[] {
  if (event.type !== "tool_call_start" && event.type !== "tool_call_done" && event.type !== "user_echo") return [];
  return watchStepsFor(event, { items: pageItems, parts: watchParts, focus: pageFocusId });
}

/** Tests only. */
export function _resetWatch(): void {
  calls.clear();
  turn.clear();
  for (const g of generic.values()) g.off();
  generic.clear();
  matcher = lexicalMatch;
}

// ── the page's items ───────────────────────────────────────────────────

/** An item on screen, with its element. */
export interface PageItem extends WatchItem {
  el: HTMLElement;
}

/** Where the items are: the ACTIVE bar's content slot (TopicBar, PhoneShell). */
const ROOT = "#main-content";
/** What looks like an item. A graph CANVAS (`.react-flow`) is never scanned:
 *  its nodes register themselves with ids (canvas-copresence.tsx), and what is
 *  INSIDE a node — a markdown note's table cells, measured: 13 of them were the
 *  /flow page's whole item list — is not an item of the page. */
const ITEM_LIKE = "[data-srow-title], tbody > tr, [role=row], [role=listitem], li, article, [data-card]";
/** What never is one: chrome, menus, controls, okuro's own marks. */
const NOT_AN_ITEM =
  "nav, [role=navigation], [role=tablist], [role=menu], [role=menubar], [role=toolbar], [aria-hidden=true], .co-tagbox, .co-mark, [data-testid=chat-panel], .react-flow";
/** At most this many elements are looked at. */
const SCAN = 400;

/** A generic item the scan registered as a target (`item:<label>`). */
const generic = new Map<string, { el: HTMLElement; off: () => void }>();

/** The readable text nodes of an element — not okuro's mark, not an icon. */
function texts(el: Element): string[] {
  const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT, {
    acceptNode: (n) =>
      !n.textContent?.trim() || n.parentElement?.closest(".co-mark, svg, [aria-hidden=true]")
        ? NodeFilter.FILTER_REJECT
        : NodeFilter.FILTER_ACCEPT,
  });
  const out: string[] = [];
  for (let n = walker.nextNode(); n && out.length < 24; n = walker.nextNode()) out.push(n.textContent!.trim());
  return out;
}

/** What an item is called: its aria-label, its row title, its heading, its
 *  first truncated line, else its first text. Null when there is none, or a
 *  paragraph. */
export function labelOf(el: Element): string | null {
  const aria = el.getAttribute("aria-label");
  const titled = el.matches("[data-srow-title]") ? el : el.querySelector("[data-srow-title], h1, h2, h3, h4, h5, h6, [role=heading], .truncate");
  // Text nodes joined with a space: "Meridian" + "big graphics card" are two words.
  const raw = aria ?? (titled ? texts(titled).join(" ") : texts(el)[0]);
  const t = raw?.replace(/\s+/g, " ").trim() ?? "";
  return t.length >= 2 && t.length <= LABEL_CHARS ? t : null;
}

const slug = (label: string) => wordsOf(label).join("-").replace(/[^\p{L}\p{N}.-]+/gu, "-").slice(0, 60) || "x";

/**
 * The items the active pane shows, on demand: the rows pages registered,
 * with their ids, then what the bounded scan finds. A found item is
 * registered as `item:<label>` so the blob can go to it (copresence.ts
 * `locate`); the scan's previous registrations that are gone are dropped.
 */
export function pageItems(): PageItem[] {
  if (typeof document === "undefined") return [];
  const out: PageItem[] = [];
  const registered: HTMLElement[] = [];
  // What the user SEES first: a canvas's nodes inside its box before the ones
  // panned away (the packet keeps MAX_ITEMS; shell/chat/canvas.ts inSight).
  const listed = listTargets().filter((t) => !t.key.startsWith("item:"));
  listed.sort((a, b) => Number(inSight(b.el)) - Number(inSight(a.el)));
  for (const t of listed) {
    registered.push(t.el);
    const label = t.label ?? labelOf(t.el);
    if (!label || out.length >= MAX_ITEMS) continue;
    out.push({ key: t.key, label, id: t.key.slice(t.key.indexOf(":") + 1), el: t.el, ...(t.aliases?.length ? { aliases: t.aliases } : {}) });
  }
  const root = document.querySelector<HTMLElement>(ROOT);
  const found = new Map<string, HTMLElement>();
  if (root) {
    const taken = new Set<HTMLElement>();
    const all = root.querySelectorAll<HTMLElement>(ITEM_LIKE);
    for (let i = 0; i < all.length && i < SCAN && out.length < MAX_ITEMS; i++) {
      const hit = all[i]!;
      const el = hit.matches("[data-srow-title]") ? (hit.closest<HTMLElement>(".srow") ?? hit.parentElement ?? hit) : hit;
      if (taken.has(el) || el.closest(NOT_AN_ITEM)) continue;
      taken.add(el);
      // A registered row wins over the scan, inside it or around it.
      if (registered.some((r) => r === el || r.contains(el) || el.contains(r))) continue;
      if (!shown(el)) continue;
      const label = labelOf(hit.matches("[data-srow-title]") ? hit : el);
      if (!label) continue;
      let key = `item:${slug(label)}`;
      for (let n = 2; found.has(key); n++) key = `item:${slug(label)}~${n}`;
      found.set(key, el);
      out.push({ key, label, el });
    }
  }
  // Keep the targets in step with the scan: the blob goes to `item:` keys.
  for (const [key, g] of generic) {
    if (found.get(key) === g.el) continue;
    g.off();
    generic.delete(key);
  }
  for (const [key, el] of found) {
    if (generic.has(key)) continue;
    const item = out.find((o) => o.key === key)!;
    generic.set(key, { el, off: coTargetRef(key, item.label)(el) });
  }
  return out;
}
