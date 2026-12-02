// <!-- AGENT_HEADER
// role: code
// purpose: How okuro-studio keeps a flow on the server (S1-c). FlowSaver is
//   the canvas's autosave: every change (re)starts a timer, so a burst of
//   edits makes ONE save SAVE_DELAY_MS after the last; one save at a time,
//   each naming the version the last one answered (optimistic concurrency).
//   A draft (nothing stored yet) is created by its first change. A version
//   conflict (another tab or window saved first) or an empty canvas the
//   server will not save over nodes HOLDS it: the user's changes stay on the
//   canvas and are kept, nothing is sent, and the page asks — load the saved
//   version (a new saver on it) or `saveOver` the server's version with the
//   canvas as it is (an empty one with allow_empty). Another isolation or a
//   flow gone stops it for good — the page says why, it never writes over
//   the server. An empty canvas over a saved flow that has nodes is not sent
//   by an autosave ("held": the page asks the same two things); only Clear
//   canvas (`clear`) or the user's "Keep it empty" sends one, with
//   allow_empty. An EMPTY hold follows the canvas: nodes added again lift it
//   and normal saving resumes. A save that does not reach the server is tried
//   again on a timer until it lands. The page asks the saver before it leaves
//   a flow (`unsaved`, `held`, `state`); a stopped saver says so ("stopped"),
//   it never reads as saved. A save never leaves the isolation scope the
//   flow was opened in. importBrowserFlow moves the flow Studio B1 kept in
//   this browser (localStorage okuro.studio.v1.<scope>) to the server, ONCE
//   per scope and for the CURRENT scope only; the browser copy stays and a
//   sibling key (importedKey) records that it was moved.
// index: SAVE_DELAY_MS | SaveState | SaverApi | SaverEvents | OpenedFlow | FlowSaver
//   | importedKey | ImportOutcome | importBrowserFlow | refusalWords | savedWords
//   | CONFLICT_WORDS | EMPTY_WORDS
// AGENT_HEADER_END -->
import { ApiError } from "./api";
import { flowKey, type StudioDoc } from "./studio-graph";
import {
  plainReason, refusalOf, scopeMark, studioFlowsApi, type FlowRefusal, type FlowSave, type FlowSummary,
} from "./studio-flows-api";

export const SAVE_DELAY_MS = 800;
/** The first wait before a save that did not land is tried again (doubles, up to RETRY_MAX_MS). */
export const RETRY_MS = 2_000;
const RETRY_MAX_MS = 30_000;

/** What the save line shows. */
export type SaveState =
  | "saved"    // the server has what the canvas shows
  | "draft"    // nothing stored yet: the first change stores it
  | "waiting"  // a change waits for its save
  | "saving"
  | "held"     // an empty canvas the server keeps nodes for: not sent, the page asks
  | "failed"   // not reached; tried again by itself on a timer (and on the next change)
  | "conflict" // refused (saved elsewhere first, or empty over nodes): the user's changes wait for their choice
  | "stopped"; // no more saves (another isolation, gone, left): the page locks the canvas

export interface SaverApi {
  create: (body: { name?: string; doc: StudioDoc }) => Promise<FlowSummary>;
  save: (id: string, body: FlowSave, keepalive?: boolean) => Promise<FlowSummary>;
}

export interface SaverEvents {
  state: (s: SaveState, message?: string) => void;
  /** a save landed; `created` = it made the draft a stored flow */
  saved: (f: FlowSummary, created: boolean) => void;
  /** the server refused: a version conflict or an empty canvas over nodes
   *  holds the saver (saveOver resumes it), any other refusal stops it */
  refused: (r: FlowRefusal) => void;
}

/** The flow as the page opened it (a draft has no id). */
export interface OpenedFlow {
  id: string | null;
  version: number;
  name: string;
  doc: StudioDoc;
}

interface Edit {
  doc: StudioDoc;
  name: string;
  key: string;
  clear: boolean;
}

function keyOf(doc: StudioDoc, name: string): string {
  return JSON.stringify([name, doc]);
}

function plain(e: unknown): string {
  return plainReason(e, "okuro could not be reached");
}

export class FlowSaver {
  private id: string | null;
  private version: number;
  private name: string;
  private savedKey: string;
  private savedNodes: number;
  private pending: Edit | null = null;
  /** the key of the change being sent right now (null = none in flight) */
  private sending: string | null = null;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private running: Promise<void> | null = null;
  private stopped = false;
  /** a refusal waits for the user's choice (conflict: saved elsewhere first ·
   *  empty: an empty canvas over nodes): changes are kept, none is sent */
  private hold: "conflict" | "empty" | null = null;
  /** the last state said (the save line's word) */
  private now: SaveState;
  /** the wait before the next try of a save that did not land (0 = none failed) */
  private retry = 0;
  /** the isolation scope the flow was opened in (strict, scopeMark): another scope —
   *  or one never known — means no write from this saver */
  private readonly opened = scopeMark();

  constructor(
    private readonly api: SaverApi,
    private readonly on: SaverEvents,
    opened: OpenedFlow,
    private readonly delay = SAVE_DELAY_MS,
    private readonly retryMs = RETRY_MS,
  ) {
    this.id = opened.id;
    this.version = opened.version;
    this.name = opened.name;
    this.savedKey = opened.id ? keyOf(opened.doc, opened.name) : "";
    this.savedNodes = opened.id ? opened.doc.nodes.length : 0;
    this.now = opened.id ? "saved" : "draft";
  }

  private say(s: SaveState, message?: string): void {
    this.now = s;
    if (message === undefined) this.on.state(s);
    else this.on.state(s, message);
  }

  /** The stored id (null = a draft). */
  get flowId(): string | null {
    return this.id;
  }

  /** The last state said (the save line's word). */
  get state(): SaveState {
    return this.now;
  }

  /** The server has what the canvas showed at the last change. */
  get saved(): boolean {
    return this.now === "saved" && !!this.id && !this.pending && !this.hold && !this.stopped;
  }

  /** What a refusal holds for the user's choice (null = nothing held). */
  get held(): "conflict" | "empty" | null {
    return this.stopped ? null : this.hold;
  }

  /** Leaving now would lose the user's changes: held by a refusal, an empty
   *  canvas not sent, a save that did not land, or one still waiting. */
  get unsaved(): boolean {
    if (this.stopped) return false;
    return !!this.hold || this.now === "held" || this.now === "failed" || !!this.pending || !!this.running;
  }

  /** No more saves for good (the page locks the canvas). */
  get isStopped(): boolean {
    return this.stopped;
  }

  /** The canvas (or the name) changed: saved SAVE_DELAY_MS after the last change. */
  change(doc: StudioDoc, name: string = this.name): void {
    if (this.stopped) return;
    this.name = name;
    const key = keyOf(doc, name);
    if (this.hold === "empty" && doc.nodes.length) {
      // the empty question was about an empty canvas: nodes again lift it, normal saving resumes
      this.hold = null;
    } else if (this.hold) {
      // kept for the user's choice, never sent before it
      this.pending = { doc, name, key, clear: false };
      return;
    }
    if (this.pending?.key === key) return; // already waiting: keep its timer
    if (this.running && key === this.sending) {
      // the save in flight already IS this canvas: nothing newer to send (a
      // change made in the same moment as a run's save, then echoed by the
      // page). A save that fails keeps it as pending, so nothing is lost.
      this.cancel();
      return;
    }
    if (!this.running && key === this.savedKey) {
      this.cancel();
      this.say(this.id ? "saved" : "draft");
      return;
    }
    if (!doc.nodes.length && (!this.id || this.savedNodes > 0)) {
      // never empty a flow that has nodes by an autosave (a load race looks
      // exactly like this); a draft with nothing on it is not worth storing
      this.cancel();
      this.say(this.id ? "held" : "draft");
      return;
    }
    this.pending = { doc, name, key, clear: false };
    this.say("waiting");
    if (this.timer) clearTimeout(this.timer);
    this.timer = setTimeout(() => void this.flush(), this.delay);
  }

  /** Clear canvas: the empty flow is saved now, allowed to replace nodes. */
  clear(doc: StudioDoc): Promise<void> {
    if (this.stopped) return Promise.resolve();
    this.pending = { doc, name: this.name, key: keyOf(doc, this.name), clear: true };
    return this.flush();
  }

  /** The user's choice after a refusal: `doc` (the canvas as it is now)
   *  saved over `version`, the version the server has — "Save mine over it",
   *  or with `allowEmpty` "Keep it empty". */
  saveOver(doc: StudioDoc, version: number, opts: { allowEmpty?: boolean } = {}): Promise<void> {
    // only a held saver is resumed (a second click must not rewind the version)
    if (this.stopped || !this.hold) return Promise.resolve();
    // a Clear canvas made while the choice was open stays a Clear canvas
    const clear = !doc.nodes.length && (!!opts.allowEmpty || !!this.pending?.clear);
    this.hold = null;
    this.version = version;
    this.pending = { doc, name: this.name, key: keyOf(doc, this.name), clear };
    return this.flush();
  }

  /** Save the waiting change now (the page goes away: `keepalive`). */
  async flush(keepalive = false): Promise<void> {
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
    while (this.running) await this.running;
    const next = this.pending;
    if (!next || this.stopped || this.hold) return;
    this.pending = null;
    if (next.key === this.savedKey && !next.clear) {
      this.say(this.id ? "saved" : "draft");
      return;
    }
    const run = this.send(next, keepalive);
    this.running = run;
    this.sending = next.key;
    try {
      await run;
    } finally {
      this.running = null;
      this.sending = null;
    }
  }

  /** No more saves (a waiting change is dropped — flush first to keep it).
   *  Says "stopped": a stopped saver never reads as saved. */
  stop(): void {
    if (this.stopped) return;
    this.stopped = true;
    this.cancel();
    this.say("stopped");
  }

  private cancel(): void {
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
    this.pending = null;
  }

  private async send(next: Edit, keepalive: boolean): Promise<void> {
    // a flow never leaves the isolation scope it was opened in
    if (!this.opened()) {
      this.stop();
      return;
    }
    this.say("saving");
    const created = !this.id;
    // the scope is checked again AFTER the answer: one that lands after the
    // scope changed (red locked mid-request) is dropped, never reported
    const same = scopeMark();
    try {
      const got = this.id
        ? await this.api.save(this.id, {
          doc: next.doc, version: this.version, ...(next.name ? { name: next.name } : {}),
          ...(next.clear ? { allow_empty: true } : {}),
        }, keepalive)
        : await this.api.create({ ...(next.name ? { name: next.name } : {}), doc: next.doc });
      if (!same()) {
        this.stop();
        return;
      }
      this.id = got.id;
      this.version = got.version;
      this.name = got.name ?? next.name;
      this.savedKey = keyOf(next.doc, this.name);
      this.savedNodes = next.doc.nodes.length;
      this.retry = 0;
      this.on.saved(got, created);
      this.say(this.pending ? "waiting" : "saved");
    } catch (e) {
      if (!same()) {
        this.stop();
        return;
      }
      const refusal = refusalOf(e);
      if (refusal?.kind === "stale" || refusal?.kind === "empty") {
        // held, not stopped: the change stays (a newer one wins) for the user's choice;
        // the server no longer has what this saver last saved
        this.hold = refusal.kind === "stale" ? "conflict" : "empty";
        this.pending ??= next;
        this.savedKey = "";
        this.say("conflict");
        this.on.refused(refusal);
        return;
      }
      if (refusal) {
        this.stop();
        this.on.refused(refusal);
        return;
      }
      // not reached: the change is kept (a newer one wins) and tried again by
      // itself on a timer — waiting longer each time — until it lands
      this.pending ??= next;
      this.retry = this.retry ? Math.min(this.retry * 2, RETRY_MAX_MS) : this.retryMs;
      this.say("failed", plain(e));
      if (!this.timer) this.timer = setTimeout(() => void this.flush(), this.retry);
    }
  }
}

/** Where this browser notes that scope's B1 flow was moved to the server — a
 *  sibling of flowKey under another prefix, so it is never a flow key itself. */
export function importedKey(scope: string): string {
  return `okuro.studio.imported.${scope}`;
}

/** How long another tab's move of the same flow is waited for. */
const CLAIM_MS = 60_000;

export type ImportOutcome =
  /** nothing kept in this browser for this scope, or it was moved already */
  | { kind: "none" }
  | { kind: "imported"; flow: FlowSummary }
  /** the server will not keep it: noted, never tried again; the browser copy stays */
  | { kind: "refused"; message: string }
  /** not reached: tried again the next time Studio opens */
  | { kind: "failed"; message: string };

interface Mark {
  id?: string;
  refused?: string;
  pending?: number;
  at?: string;
}

function readMark(key: string): Mark | null {
  try {
    const raw = window.localStorage.getItem(key);
    const got = raw ? (JSON.parse(raw) as unknown) : null;
    return got && typeof got === "object" ? (got as Mark) : null;
  } catch {
    return null;
  }
}

function writeMark(key: string, mark: Mark | null): void {
  try {
    if (mark) window.localStorage.setItem(key, JSON.stringify(mark));
    else window.localStorage.removeItem(key);
  } catch {
    // a blocked storage: the move is simply tried again next time
  }
}

function browserFlow(scope: string): Record<string, unknown> | null {
  try {
    const raw = window.localStorage.getItem(flowKey(scope));
    const doc = raw ? (JSON.parse(raw) as unknown) : null;
    if (!doc || typeof doc !== "object" || Array.isArray(doc)) return null;
    const nodes = (doc as { nodes?: unknown }).nodes;
    // an empty canvas is nothing to move
    return Array.isArray(nodes) && nodes.length === 0 ? null : (doc as Record<string, unknown>);
  } catch {
    return null;
  }
}

const moving = new Map<string, Promise<ImportOutcome>>();

/** Move the flow Studio B1 kept in this browser for `scope` — the CURRENT
 *  scope, never another one's key — to the server, once. Calls for one scope
 *  while a move runs share it. */
export function importBrowserFlow(
  scope: string,
  importDoc: (doc: unknown) => Promise<FlowSummary> = (doc) => studioFlowsApi.importDoc(doc),
  now: () => number = Date.now,
): Promise<ImportOutcome> {
  const running = moving.get(scope);
  if (running) return running;
  const run = moveOnce(scope, importDoc, now).finally(() => moving.delete(scope));
  moving.set(scope, run);
  return run;
}

async function moveOnce(
  scope: string, importDoc: (doc: unknown) => Promise<FlowSummary>, now: () => number,
): Promise<ImportOutcome> {
  const key = importedKey(scope);
  const mark = readMark(key);
  if (mark?.id || mark?.refused) return { kind: "none" };
  if (mark?.pending && now() - mark.pending < CLAIM_MS) return { kind: "none" }; // another tab moves it
  const doc = browserFlow(scope);
  if (!doc) return { kind: "none" };
  writeMark(key, { pending: now() });
  try {
    const flow = await importDoc(doc);
    writeMark(key, { id: flow.id, at: new Date(now()).toISOString() });
    return { kind: "imported", flow };
  } catch (e) {
    if (e instanceof ApiError && e.status === 422) {
      const why = plainReason(e, "okuro could not read it");
      writeMark(key, { refused: why, at: new Date(now()).toISOString() });
      return { kind: "refused", message: why };
    }
    writeMark(key, null);
    return { kind: "failed", message: plain(e) };
  }
}

/** A version conflict in plain words; the page offers "Load the saved
 *  version" and "Save mine over it" with it. */
export const CONFLICT_WORDS =
  "This flow was saved somewhere else (another tab or window) after you opened it, so your changes are not saved yet. "
  + "They are still on the canvas. Load the saved version to drop your changes, or save yours over it to drop the other one.";

/** An empty canvas over a flow that has nodes, in plain words; the page
 *  offers "Restore the saved flow" and "Keep it empty" with it. */
export const EMPTY_WORDS =
  "The canvas is empty, but the saved flow has nodes, so nothing was saved yet. "
  + "Restore the saved flow, or keep it empty to save it empty.";

/** A refusal in plain words, for the notice above the canvas. */
export function refusalWords(r: FlowRefusal): string {
  switch (r.kind) {
    case "stale":
      return CONFLICT_WORDS;
    case "empty":
      return EMPTY_WORDS;
    case "scope":
      return "This flow belongs to another isolation, so the change was not saved here. Nothing was moved across.";
    case "readonly":
      return "This flow came from normal okuro — copy it into this mode to change it. Nothing was saved.";
    case "film":
      return "This flow is made from a film — change it in Shots. Nothing was saved.";
    case "gone":
      return "This flow was deleted somewhere else, so the change was not saved.";
  }
}

/** The save line in plain words. */
export function savedWords(s: SaveState, message?: string): string {
  switch (s) {
    case "saved": return "Saved";
    case "draft": return "Not saved yet: okuro saves it with your first change";
    case "waiting":
    case "saving": return "Saving…";
    case "held": return "Not saved yet: the canvas is empty — choose below";
    case "failed": return `Not saved: ${message ?? "okuro could not be reached"}. okuro tries again by itself.`;
    case "conflict": return "Not saved yet: choose below what to keep";
    case "stopped": return "Not saved — this flow is locked";
  }
}
