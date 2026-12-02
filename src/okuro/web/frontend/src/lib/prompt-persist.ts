// <!-- AGENT_HEADER
// role: code
// purpose: Prompt persistence (okuro-produce, owner decision 2026-10-19 12:20
//   "A: small package right after the chips"): the Make box's Prompt as it is
//   stored and how it comes back. boxPrompt = the box -> the stored Prompt
//   (+ its DRAFT lists, kept WITH it and never written to the library — only
//   "Keep in your lists" does that); boxOf = a stored Prompt -> the box;
//   restorePrompt = the order on load (this device's current Prompt -> the
//   most recent one -> an empty box); PromptSaver = create on first content,
//   then ONE debounced PUT per burst of edits: one row per box session,
//   updated in place. The box's own view state (Auto chosen, Words or Canvas
//   shown, and — model shelf M4 — the kind set on the kind chip) rides in
//   layout.make — layout is state the rules never read.
//   "Current" is per device (localStorage); "Recent" is the server's list,
//   the same on every device. ISOLATION (isolation-carryover, 2026-11-01): a box
//   session saves only in the isolated scope it was read or typed in
//   (lib/isolation-scope) — after a change it drops its edit, never saves it
//   in the new scope; a change of scope forgets this device's current Prompt.
// index: CURRENT_KEY | NEW_PROMPT | SAVE_DELAY_MS | RECENT_SHOWN | readCurrent | writeCurrent | BoxFields | boxPrompt | hasContent | boxOf | restorePrompt | SaverApi | PromptSaver | recentLine
// AGENT_HEADER_END -->
import { ApiError } from "./api";
import { formatAge } from "./format";
import type { PromptListBody, PromptModel, SavedPrompt, StoredPrompt } from "./make-api";
import { onScopeChange, scopeNow } from "./isolation-scope";
import { docOf } from "./prompt-sets";
import { errorParts } from "@/lib/error-toast";

/** This device's current Prompt (its id), or NEW_PROMPT after "New prompt". */
export const CURRENT_KEY = "okuro-make-prompt";

// the current Prompt's id belongs to the scope it was opened in
onScopeChange(() => {
  try {
    localStorage.removeItem(CURRENT_KEY);
  } catch {
    /* storage off: nothing kept */
  }
});
/** "New prompt" was the last thing done here: a reload keeps the box empty. */
export const NEW_PROMPT = "new";
/** A save goes this long after the LAST edit of a burst. */
export const SAVE_DELAY_MS = 1000;
/** How many Prompts "Recent" lists. */
export const RECENT_SHOWN = 10;

export function readCurrent(): string | null {
  try {
    return localStorage.getItem(CURRENT_KEY);
  } catch {
    return null; // storage off (private mode): no current Prompt here
  }
}

export function writeCurrent(id: string): void {
  try {
    localStorage.setItem(CURRENT_KEY, id);
  } catch {
    /* storage off: the box still saves, a reload opens the most recent */
  }
}

/** The Make box as far as a Prompt keeps it. */
export interface BoxFields {
  /** the Prompt's name; "" = none yet (Recent shows its first words) */
  name: string;
  /** the words while the box has no sets */
  words: string;
  /** the Prompt while it has sets, and its draft lists by id */
  sets: { prompt: PromptModel; drafts: Record<string, PromptListBody> } | null;
  /** the pick seed of a words-only Prompt (a Prompt with sets keeps its own) */
  pickSeed: number;
  /** the Module the box would run: the chosen one, or Auto's guess; null = none */
  module: string | null;
  /** the person left the Module on Auto */
  auto: boolean;
  /** the quality — only one the Module declares (the store refuses others) */
  quality: string | null;
  /** the chips that are on for `module`, in the order they were pressed */
  engines: string[];
  shown: "words" | "canvas";
  /** model shelf M4: the kind the person set on the kind chip for `module`
   *  (absent / null = okuro guesses). It rides in layout.make with the box's
   *  other own state: a Prompt Set run takes no kind, so no rule reads it. */
  kind?: string | null;
}

/** The stored Prompt the box is — built in ONE key order, so the same box
 *  always gives the same JSON and an unchanged box is never saved again. */
export function boxPrompt(b: BoxFields): SavedPrompt {
  const base = b.sets?.prompt;
  const { make: _view, ...layout } = base?.layout ?? {};
  const engines = b.module ? b.engines : [];
  return {
    name: b.name,
    module: b.module,
    quality: b.module ? b.quality : null,
    pick_seed: base ? base.pick_seed : b.pickSeed,
    segments: base ? base.segments : [{ text: b.words }],
    sets: base ? base.sets : [],
    exclusions: base ? base.exclusions : [],
    layout: {
      ...layout,
      make: { auto: b.auto, shown: b.sets ? b.shown : "words", ...(b.module && b.kind ? { kind: b.kind } : {}) },
    },
    ...(engines.length ? { engines: [...engines] } : {}),
    drafts: b.sets ? Object.values(b.sets.drafts) : [],
  };
}

/** Something worth a stored Prompt: words, or a set. */
export function hasContent(b: Pick<BoxFields, "words" | "sets">): boolean {
  return !!b.sets || b.words.trim() !== "";
}

/** A stored Prompt back in the box: its words or sets (with their drafts),
 *  Module, quality, chips, canvas layout and view. */
/** What expand reads of a Prompt and its lists — the words, sets, exclusions, pick seed and the
 *  lists' items; never its name, layout, Module, quality or models (expand names none of them). Two
 *  equal shapes expand to the same rows, so a box whose shape is still the stored Prompt's may read
 *  the stored Prompt's rows by its id (GET) instead of sending what it shows (class A11). */
export function expandShape(prompt: Pick<PromptModel, "segments" | "sets" | "exclusions" | "pick_seed">,
  lists: readonly PromptListBody[]): string {
  return JSON.stringify([prompt.segments, prompt.sets, prompt.exclusions ?? [], prompt.pick_seed,
    [...lists].map((l) => [l.id, l.items]).sort((a, b) => String(a[0]).localeCompare(String(b[0])))]);
}

export function boxOf(p: StoredPrompt): BoxFields {
  const { make, ...layout } = p.layout ?? {};
  const view = (make && typeof make === "object" ? make : {}) as { auto?: unknown; shown?: unknown; kind?: unknown };
  const withSets = p.sets.length > 0;
  // the box's own Prompt: as P4 makes it (module, quality and chips are the box's)
  const prompt: PromptModel = {
    name: p.name, module: null, quality: null, pick_seed: p.pick_seed,
    segments: p.segments, sets: p.sets, exclusions: p.exclusions, layout,
  };
  return {
    name: p.name ?? "",
    words: withSets ? "" : docOf(p),
    sets: withSets ? { prompt, drafts: Object.fromEntries((p.drafts ?? []).map((d) => [d.id, d])) } : null,
    pickSeed: p.pick_seed,
    module: p.module,
    auto: view.auto === true || !p.module,
    quality: p.quality,
    engines: p.engines ?? [],
    shown: withSets && view.shown === "canvas" ? "canvas" : "words",
    ...(p.module && typeof view.kind === "string" && view.kind ? { kind: view.kind } : {}),
  };
}

/** What the box opens with: this device's current Prompt, else the most
 *  recent stored one, else nothing (an empty box). A current Prompt that is
 *  gone (404) falls through to the most recent; "New prompt" keeps it empty. */
export async function restorePrompt(
  api: { get: (id: string) => Promise<StoredPrompt>; prompts: (recent?: number) => Promise<{ prompts: StoredPrompt[] }> },
  current: string | null,
): Promise<StoredPrompt | null> {
  if (current === NEW_PROMPT) return null;
  if (current) {
    try {
      return await api.get(current);
    } catch (e) {
      if (!(e instanceof ApiError && e.status === 404)) throw e;
    }
  }
  const { prompts } = await api.prompts(1);
  return prompts?.[0] ?? null;
}

export interface SaverApi {
  create: (p: SavedPrompt, keepalive?: boolean) => Promise<StoredPrompt>;
  replace: (id: string, p: SavedPrompt, keepalive?: boolean) => Promise<StoredPrompt>;
}

interface Pending {
  key: string;
  body: SavedPrompt;
}

/** One box session: one stored row, its last saved JSON, the edit waiting. */
class Session {
  id: string | null;
  saved: string;
  pending: Pending | null = null;
  timer: ReturnType<typeof setTimeout> | null = null;
  running: Promise<void> | null = null;
  /** the isolated scope its Prompt was read or typed in (null = not known yet: the first answer) */
  scope: string | null = scopeNow();

  constructor(id: string | null, saved: string) {
    this.id = id;
    this.saved = saved;
  }
}

/**
 * The Make box's auto-save. `change` on every render with the box's Prompt:
 * a new edit (re)starts the timer, the same Prompt again does nothing, so a
 * burst of edits makes ONE request, SAVE_DELAY_MS after its last edit. The
 * first save creates the row (only once there is content); every later one
 * replaces it. One request at a time per session; edits made meanwhile wait
 * for it. A failure keeps the edit (the next edit or flush tries again) and
 * reports the server's sentence. `open` starts another session (a Prompt
 * reopened, or "New prompt") after saving the old one's last edit at once.
 */
export class PromptSaver {
  private cur: Session;

  constructor(
    private readonly api: SaverApi,
    private readonly on: {
      /** a save landed; `current` = it is the box's own session */
      saved: (p: StoredPrompt, current: boolean) => void;
      /** the box's own save failed: the server's sentence */
      failed: (message: string) => void;
    },
    private readonly delay = SAVE_DELAY_MS,
  ) {
    this.cur = new Session(null, "");
  }

  /** The stored id of the box's session (null = nothing stored yet). */
  get id(): string | null {
    return this.cur.id;
  }

  /** A session starts: a stored Prompt (its id and its Prompt as stored) or an empty box. */
  open(id: string | null, stored: SavedPrompt | null): void {
    const old = this.cur;
    this.cur = new Session(id, stored ? JSON.stringify(stored) : "");
    void this.flushSession(old, false);
  }

  /** The box's own reading of the Prompt it just opened becomes the session's saved form. What
   *  the box fills in on open (a quality the Module declares, Auto's Module, the chips) is not the
   *  person's edit, so opening a Prompt never writes it back (class A11). An edit already
   *  waiting is kept: it is the person's. */
  adopt(body: SavedPrompt): void {
    const s = this.cur;
    if (s.pending || s.running) return;
    s.saved = JSON.stringify(body);
  }

  /** The box's Prompt now. `create` = it has content (a first save may make the row). */
  change(body: SavedPrompt, create: boolean): void {
    const s = this.cur;
    const key = JSON.stringify(body);
    if (s.pending?.key === key) return; // the edit already waiting: keep its timer
    if (!s.running && (key === s.saved || (!s.id && !create))) {
      // saved as it is, or nothing stored and nothing worth storing
      this.cancel(s);
      return;
    }
    s.pending = { key, body };
    if (s.timer) clearTimeout(s.timer);
    s.timer = setTimeout(() => void this.flushSession(s, false), this.delay);
  }

  /** Save the waiting edit now (leaving the page: `keepalive`). */
  flush(keepalive = false): Promise<void> {
    return this.flushSession(this.cur, keepalive);
  }

  private cancel(s: Session): void {
    if (s.timer) clearTimeout(s.timer);
    s.timer = null;
    s.pending = null;
  }

  private async flushSession(s: Session, keepalive: boolean): Promise<void> {
    if (s.timer) clearTimeout(s.timer);
    s.timer = null;
    while (s.running) await s.running;
    const next = s.pending;
    if (!next) return;
    s.pending = null;
    if (next.key === s.saved) return;
    const run = this.send(s, next, keepalive);
    s.running = run;
    try {
      await run;
    } finally {
      s.running = null;
    }
  }

  private async send(s: Session, next: Pending, keepalive: boolean): Promise<void> {
    // a Prompt never leaves the scope it was read or typed in: after a change it is dropped
    s.scope ??= scopeNow();
    if (s.scope !== scopeNow()) {
      s.pending = null;
      return;
    }
    let rec: StoredPrompt;
    try {
      try {
        rec = s.id ? await this.api.replace(s.id, next.body, keepalive) : await this.api.create(next.body, keepalive);
      } catch (e) {
        // the row went (deleted elsewhere, and no other scope keeps it — the server
        // answers 409 for that): the box is never lost — a new row, but ONLY in the
        // scope the Prompt was typed in; a change while the PUT ran drops it
        if (!(s.id && e instanceof ApiError && e.status === 404)) throw e;
        if (s.scope !== scopeNow()) {
          s.pending = null;
          return;
        }
        s.id = null;
        rec = await this.api.create(next.body, keepalive);
      }
      if (typeof rec?.id !== "string") throw new Error("the server kept no Prompt");
    } catch (e) {
      if (!s.pending) s.pending = next; // kept: the next edit or flush tries again
      if (s === this.cur && s.scope === scopeNow()) this.on.failed(errorParts(e).message);
      return;
    }
    if (s.scope !== scopeNow()) return; // the scope changed while it ran: no longer the page's
    s.id = rec.id;
    s.saved = next.key;
    this.on.saved(rec, s === this.cur);
  }
}

/** One "Recent prompts" entry: its name or first words, Module, sets, when. */
export function recentLine(
  p: StoredPrompt,
  moduleName: (id: string) => string,
): { title: string; module: string; sets: string; when: string } {
  const named = new Map(p.sets.map((s) => [s.id, s.name]));
  const words = p.segments
    .map((s) => (s.set !== undefined ? named.get(s.set) ?? "" : s.text))
    .join("").replace(/\s+/g, " ").trim();
  const cut = words.length > 60 ? `${words.slice(0, 59).trimEnd()}…` : words;
  const n = p.sets.length;
  return {
    title: p.name.trim() || cut || "Nothing written yet",
    module: p.module ? moduleName(p.module) : "Auto",
    sets: n === 0 ? "words only" : n === 1 ? "1 set" : `${n} sets`,
    when: formatAge(p.updated_at),
  };
}
