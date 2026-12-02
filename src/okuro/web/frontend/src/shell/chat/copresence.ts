// SPDX-License-Identifier: Apache-2.0
/**
 * CO-PRESENCE — SPIKE (owner rulings 2026-11-04/05). okuro is ONE blob that
 * lives in the chat panel and goes out onto the page to work.
 *
 *   HOME IS THE CHAT. While the panel is open (and the switch is on) the
 *   sidebar's blob leaves for the panel's stage — the upper third of the chat —
 *   and answers from there. Closing the panel sends it back to the sidebar.
 *   EVERY TRIP STARTS AND ENDS IN THE CHAT: a tool that touches something on
 *   the page sends the blob out to it; when the work is done it flies home.
 *   THE PAGE FOLLOWS OKURO: the layer scrolls the target into view first.
 *   IT SHOWS, TOO: `ui_point` sends it to a control ("where do I make a new
 *   note?"), where it pulses until the user clicks — then it goes home.
 *   A SCRIPTED TOUR may make the SIDE PANEL home instead (`side`, set by
 *   shell/tour/driver.ts): its trips start and end at the sidebar's blob.
 *
 * WHERE IT GOES, per stream event (pure: `stepsFor`), is DATA: `CO_TOOLS`
 * holds one entry per tool — on which phase it fires (the call's start, with
 * its arguments, or its done, with its result), where the id comes from, the
 * entity kind, what okuro is doing there and the mark it leaves. A new page is
 * table rows plus a `useCopresenceTarget` on its rows; nothing here branches
 * on a tool. Besides the table:
 *   ui_point                    → the control, showing (until the user clicks)
 *   the TURN, at home           → listening / answering / working / asking,
 *                                 and idle only when the turn is over
 *                                 (THE TURN, below; lib/turn.ts)
 *   a live draft (the arguments of note_create / note_update /
 *   flow_designer_save as they are written, or a ui_stream begin)
 *                               → the EDITOR, writing, until the call is done
 * No model tokens: the events already reach the panel.
 *
 * TARGETS ARE ENTITY KEYS, NEVER SELECTORS. A page registers an element with
 * `useCopresenceTarget("note:<id>")` or, for a control okuro may show,
 * `useCopresenceTarget("ui:notes.new", "New note")` — the labelled ones are
 * the view packet's `points`, which is how the agent knows what it can show.
 * An editor registers `useCopresenceEditor("note", "note:<open id>", spot)`:
 * okuro WRITES there (beside the end of the text), never on the list row.
 *
 * REACH — how okuro gets to a thing that is not on screen ("where okuro is,
 * the focus needs to be"). Before the blob moves, the store resolves the step:
 *   1. ON SCREEN       → it goes.
 *   2. HIDDEN HERE     → the page's revealer shows it (`useCopresenceRevealer`:
 *                        expand its folder, switch the view), then it goes.
 *   3. ON ANOTHER PAGE → only for ONE item okuro reads, writes, asks about or
 *                        shows: it opens the item's page (CO_ROUTES; for a
 *                        `ui:` control or a `page:`, okuro's manual —
 *                        shell/chat/manual.ts), waits up to NAV_WAIT_MS for it
 *                        to appear, then goes — and the page stays. A control
 *                        not showing yet on the page it opened (a slow page;
 *                        an empty list renders none) lands on that page's
 *                        title, says so, and goes to the control if it mounts
 *                        while the show lasts. A WALK over several hits (a list, a
 *                        search: the "seen" steps) never changes the page: it
 *                        visits the hits it can show and says how many it
 *                        could not.
 *   4. NOWHERE         → okuro stays home and the stage caption says so in
 *                        plain words — never silently.
 * A page never loses what the user typed: no revealer clears a search.
 *
 * POINTING AT LINES — a show with a `quote` (ui_point note:<id> + the words)
 * goes to the EDITOR that has the note open, never its row: on another page,
 * or another note open, it opens the note's page first (step 3). There it
 * finds the words (shell/chat/quote.ts), scrolls them into view, lands beside
 * them and highlights them until the user clicks (or the next trip starts).
 * Words it cannot find: okuro waits at the editor's end and the stage says so.
 *
 * ON A CANVAS (a graph's nodes, shell/chat/canvas.ts) "on screen" is "in
 * sight": a node panned out of the canvas's box is reached by its canvas
 * panning to it (REACH step 2, before any page opens) — never by a scroll.
 *
 * A TOUR — ui_point `stops` (several things, in order: "three difficult
 * nodes", "the critical path"): okuro shows each stop with its words, STOP_MS
 * once it has landed — a click moves on at once — and the LAST waits for a
 * click like a single show. Only the first stop may open another page.
 *
 * A GUIDE (`ui_guide`, shell/chat/guide.ts) OWNS THE BLOB while it runs: the
 * guide places it (`guidePlace`) beside the control the user must use and
 * waits for THEIR input; research trips are not queued meanwhile, and a click
 * never sends okuro home (it is the user's answer). This store only hands the
 * event over (`onGuide`) and moves the blob; it never imports the guide.
 */
import { useEffect, useMemo, useRef, useSyncExternalStore } from "react";
import { useIsPaneActive } from "@/lib/pane-active";
import { createSeqGate } from "@/lib/seq-gate";
import { askPhrase, nowPhrase } from "@/lib/tool-phrase";
import { endsTurn, startsTurn, TURN_SILENCE_MS } from "@/lib/turn";
import type { ToolCard } from "@/types/inline";
import { ACTION_MAP, bareToolName } from "./action-router";
import { bringIntoSight, inSight, onCanvas, settled } from "./canvas";
import { clearQuote, findQuote, quoteRect, revealQuote, showQuote } from "./quote";
import {
  CO_ROUTES,
  CO_TOOLS,
  OK_OUTCOMES,
  stepsFor,
  type CoEvent,
  type CoMark,
  type CoState,
  type CoStep,
} from "./copresence-tools";
import { manualIsChrome, manualPageOf, manualRoute } from "./manual";
import { _resetParts, partsOn } from "./parts";
import { _resetWatch, firstReadThisTurn, forgetWatched, watchSteps } from "./watch";

export * from "./copresence-tools";

/** The question okuro holds at the item it is out at — answerable right there. */
export interface CoAsk {
  call: string;
  /** The same sentence the chat's consent dock asks ("Delete a note? …"). */
  phrase: string;
}

/** A show that points at words inside an item's editor (POINTING AT LINES). */
export interface CoQuote {
  /** The item the words are in (`note:<id>`); `at` is its editor. */
  of: string;
  /** The item's title as the server read it, when it sent one. */
  title: string | null;
  /** The words were found and are highlighted; false = okuro is at the editor's end. */
  found: boolean;
}

export interface CoSnapshot {
  /** The panel's "okuro on the page" switch. */
  enabled: boolean;
  /** The panel is open (desktop). */
  open: boolean;
  /** HOME IS THE SIDE PANEL — a scripted tour's first stage (shell/tour/
   *  driver.ts, owner feedback 2026-11-17): okuro flies out from the
   *  sidebar's blob and back to it, the chat panel open or not. Wins over
   *  `open` for where home is. */
  side: boolean;
  /** The layer is flying the blob back to the sidebar. */
  returning: boolean;
  /** Entity key the blob is at; null = home, in the chat. */
  at: string | null;
  state: CoState;
  label: string | null;
  /** Bumps with every step, so a second trip to the same key still flies. */
  trip: number;
  /** The CURRENT step's mark and whether it is one hit of a walk (a list or
   *  search) — said outright, so readers (the announcer) never infer them
   *  from which update happened to change the marks map. */
  mark: CoMark | null;
  walk: boolean;
  marks: ReadonlyMap<string, CoMark>;
  /** A plain-words line for the stage — why okuro could not show something. */
  caption: string | null;
  /** Out at an item, waiting for the user's answer: Allow / Not now beside it. */
  ask: CoAsk | null;
  /** Showing words inside an editor (null for any other step). */
  quote: CoQuote | null;
  /** Working at home: what okuro is doing, in plain words ("reading your
   *  notes…"); null = nothing to name (the stage says "working…"). */
  doing: string | null;
  /** Showing one stop of a tour: which of how many (null for anything else). */
  stop: { index: number; count: number } | null;
  /** A guide owns the blob (shell/chat/guide.ts): the layer shows its card,
   *  not the tag, and a click is the user's answer, not a dismiss. */
  guide: boolean;
}

/** The stream events co-presence reads, beyond the table's slice. */
export interface CoStreamEvent extends CoEvent {
  /** okuro's card: the client's id the call's argument fragments carried. */
  provider_call_id?: string;
  /** ui_stream: the kind, the target id and the op. */
  kind?: string;
  id?: string;
  op?: string;
  /** status: the lifecycle state, and its detail (the turn's end, lib/turn.ts). */
  state?: string;
  detail?: unknown;
  /** The session the event belongs to (every server event carries it). */
  session_id?: string;
}

/** How long the blob stays on each target — long enough for eyes to follow.
 *  Counted from when it has LANDED beside it (lead/owner 2026-11-06: "every
 *  part needs its full dwell after the blob has landed"), not from when the
 *  store sent it: a long smooth scroll used to eat the visit (0.1 s beside a
 *  log line 8,500 px down). */
export const STEP_MS = 1100;
/** A landing that never comes (the layer went away mid-trip) does not strand
 *  the walk: the dwell starts after this long anyway. */
export const LAND_MAX_MS = 4000;
/** After the last step it flies home. */
export const RETURN_MS = 1200;
/** A shown control waits this long for a click before okuro goes home. */
export const SHOW_MAX_MS = 30_000;
/** A TOUR's stop (not its last) is shown this long once okuro has landed
 *  beside it — long enough to read its words; a click moves on at once. */
export const STOP_MS = 2500;
/** A revealed item gets this long to appear (a folder opening, a view switch). */
export const REVEAL_WAIT_MS = 1000;
/** An opened page gets this long to show the item (owner brief: ~3 s). */
export const NAV_WAIT_MS = 3000;
/** The stage's line stays this long. */
export const CAPTION_MS = 8000;
/** A hold (a question, a draft being written) never outlives this. */
export const HOLD_MAX_MS = 120_000;
/** An answer given on the page hides its buttons; without the gate's word
 *  back within this long they return (the decision did not get through). */
export const DECIDE_WAIT_MS = 5000;
/** What the stage says when the words okuro was to point at are not in the note. */
export const QUOTE_MISSING = "I couldn't find those lines in the note.";
const POLL_MS = 50;
/** How often okuro looks for a control while it waits at its page's title. */
const REVEAL_POLL_MS = 250;

// ── the store ─────────────────────────────────────────────────────────

const EMPTY: CoSnapshot = {
  enabled: false, open: false, side: false, returning: false, at: null, state: "idle", label: null, trip: 0, mark: null, walk: false, marks: new Map(),
  caption: null, ask: null, quote: null, doing: null, stop: null, guide: false,
};
const listeners = new Set<() => void>();
let snap: CoSnapshot = EMPTY;
let armed = false;
/** THE SEQ LINE IS PER SESSION. Each session numbers its events from 0, so a
 *  cursor kept across sessions dropped every event of the next one until its
 *  seq passed the old one (measured: a second session's whole turn unseen,
 *  the stage idle while it ran) — and a turn the old one left open could
 *  never be closed. The panel names its session (`setSession`). */
const seqs = createSeqGate();
let session: string | null = null;

/** One step waiting its turn, with what reaching it needs to know. */
interface Queued {
  step: CoStep;
  /** One of several hits of a list or search: never opens another page. */
  walk: boolean;
  /** The steps of one event share a batch (a walk reports its misses once). */
  batch: number;
  /** okuro stays at the item until this call (or stream) is over. */
  hold?: string;
  /** Found by the watch (shell/chat/watch.ts) for this call: never opens
   *  another page, and goes when the call fails. */
  watch?: string;
  /** An ask's tool and arguments, for the sentence beside the buttons. */
  tool?: string;
  args?: Record<string, unknown>;
}

let queue: Queued[] = [];
/** The step the blob is at (or was last sent to). */
let current: Queued | null = null;
/** A step is being reached (revealed / its page opened): the queue waits. */
let reaching = false;
/** Bumps on every reset — a reach that outlives it lands nowhere. */
let epoch = 0;
let batchSeq = 0;
let stepTimer: ReturnType<typeof setTimeout> | null = null;
/** Layers that fly the blob (CopresenceLayer). None: nothing flies, nothing
 *  lands — the dwell counts from arrival (the store alone, in tests). */
let layers = 0;
/** The trip the current step waits to land on before its dwell starts. */
let landing: number | null = null;
let homeTimer: ReturnType<typeof setTimeout> | null = null;
let captionTimer: ReturnType<typeof setTimeout> | null = null;
/** call id → the entity key of an ask still open (its mark goes with it). */
const asking = new Map<string, string>();
/** Calls the gate is waiting on a human for (tool_approval_required). */
const awaiting = new Set<string>();
/** Calls answered from the page, until the gate's word comes back. */
const decided = new Map<string, ReturnType<typeof setTimeout>>();
/** hold id (a call id, or `ui:<kind>` for a ui_stream) → its safety timer. */
const holds = new Map<string, ReturnType<typeof setTimeout>>();
/** Live drafts already sent to their editor: the client's call id → the tool. */
const liveCalls = new Map<string, string>();
/** batch → how many of its walk steps are left, missed, and their kind. */
const walks = new Map<number, { left: number; total: number; missed: number; kind: string }>();
/** call id → its arguments, kept from the start for the done (`unlessArg`). */
const callArgs = new Map<string, Record<string, unknown>>();
/** The guide's hand-over (shell/chat/guide.ts registers it): ui_guide events. */
let guideHook: ((event: CoStreamEvent) => void) | null = null;
/** Where the blob sits for a key the guide placed it at — a group's member,
 *  the control that confirms a pick — else null (`locate`). */
let guideAim: ((key: string) => HTMLElement | null) | null = null;
/** The last trip the layer reported landed (the guide's overview dwells from it). */
let landedTrip = -1;

function emit(patch: Partial<CoSnapshot>): void {
  snap = { ...snap, ...patch };
  for (const l of listeners) l();
}

function clearAll(): void {
  for (const t of [stepTimer, homeTimer, captionTimer]) if (t) clearTimeout(t);
  stepTimer = homeTimer = captionTimer = null;
  landing = null;
  closeTurn();
  for (const t of holds.values()) clearTimeout(t);
  for (const t of decided.values()) clearTimeout(t);
  holds.clear();
  decided.clear();
  queue = [];
  current = null;
  reaching = false;
  epoch += 1;
  asking.clear();
  awaiting.clear();
  liveCalls.clear();
  walks.clear();
  callArgs.clear();
  clearQuote();
}

/** Home again: in the mood of the turn (THE TURN, below), never a guess. */
function goHome(): void {
  if (homeTimer) clearTimeout(homeTimer);
  homeTimer = null;
  current = null;
  clearQuote();
  const state = homeState();
  emit({ at: null, state, doing: state === "work" ? doing : null, label: null, ask: null, quote: null, stop: null });
}

function scheduleHome(): void {
  if (homeTimer) clearTimeout(homeTimer);
  homeTimer = null;
  // An open question / a draft being written / a shown control keeps okuro
  // where it IS — a hold left on an item it has since left never strands it.
  if ((current?.hold && holds.has(current.hold)) || snap.state === "show") return;
  homeTimer = setTimeout(() => goHome(), RETURN_MS);
}

function setCaption(text: string | null): void {
  if (captionTimer) clearTimeout(captionTimer);
  captionTimer = text ? setTimeout(() => setCaption(null), CAPTION_MS) : null;
  if (text !== snap.caption) emit({ caption: text });
}

/** The ask beside the blob, if it is out at one the gate is waiting on. */
function askNow(): CoAsk | null {
  const q = current;
  const call = q?.step.call;
  if (!q || !call || q.step.state !== "ask" || snap.at !== q.step.key) return null;
  if (!asking.has(call) || !awaiting.has(call) || decided.has(call)) return null;
  // askPhrase reads a card's tool name and arguments only.
  const phrase = askPhrase({ tool_name: q.tool ?? "", args: q.args ?? {} } as unknown as ToolCard);
  return { call, phrase };
}

function refreshAsk(): void {
  const next = askNow();
  if (next?.call !== snap.ask?.call || next?.phrase !== snap.ask?.phrase) emit({ ask: next });
}

function startHold(id: string): void {
  const prev = holds.get(id);
  if (prev) clearTimeout(prev);
  holds.set(id, setTimeout(() => releaseHold(id), HOLD_MAX_MS));
}

function releaseHold(id: string | undefined): void {
  if (!id || !holds.has(id)) return;
  clearTimeout(holds.get(id)!);
  holds.delete(id);
  if (!stepTimer && !reaching) scheduleHome();
}

/** A call is over (decided, or done): its question, buttons and hold go. */
function settle(callId: string | undefined, providerId?: string): void {
  for (const id of [callId, providerId]) {
    if (!id) continue;
    awaiting.delete(id);
    const t = decided.get(id);
    if (t) clearTimeout(t);
    decided.delete(id);
    liveCalls.delete(id);
    const key = asking.get(id);
    asking.delete(id);
    if (key && snap.marks.get(key) === "ask") {
      const next = new Map(snap.marks);
      next.delete(key);
      emit({ marks: next });
    }
    releaseHold(id);
  }
  refreshAsk();
}

const NOUN: Record<string, [string, string]> = {
  note: ["note", "notes"], flow: ["flow", "flows"], task: ["task", "tasks"], person: ["person", "people"],
  todo: ["to-do", "to-dos"], file: ["file", "files"], corpus: ["corpus", "corpora"], ui: ["control", "controls"],
  page: ["page", "pages"],
  node: ["node", "nodes"],
};
const nounOf = (kind: string, many = false) => (NOUN[kind] ?? [kind, `${kind}s`])[many ? 1 : 0];
const kindOf = (key: string) => key.slice(0, Math.max(0, key.indexOf(":")));

/** What the stage says when ONE item could not be shown. Plain words. */
export function unreachableCaption(step: CoStep, opened: boolean): string {
  const kind = kindOf(step.key);
  if (kind === "editor") return `I couldn't open the ${step.key.slice(7)} editor.`;
  const noun = nounOf(kind);
  if (opened) return `I opened its page, but couldn't find that ${noun}.`;
  return step.state === "ask" ? `That ${noun} isn't on this page — answer below.` : `That ${noun} isn't on this page.`;
}

/** What the stage says when okuro opened a control's page and the control
 *  has not shown: okuro waits at the page's title and goes to the control
 *  the moment it mounts (a page that loads slowly) for as long as the show
 *  lasts. An empty list that renders none never mounts it. */
export const CONTROL_LOADING = "Here's the page — that part hasn't shown yet.";

/** What the stage says when a walk could not show some of its hits. */
export function walkCaption(missed: number, total: number, kind: string): string {
  const noun = nounOf(kind, total !== 1);
  if (missed >= total) return total === 1 ? `That ${noun} isn't on this page.` : `These ${total} ${noun} aren't on this page.`;
  return `${missed} of ${total} ${noun} aren't on this page.`;
}

/** A walk step was reached or missed; its batch reports its misses at the end. */
function walkStep(q: Queued, reached: boolean): void {
  const w = walks.get(q.batch);
  if (!w) return;
  w.left -= 1;
  if (!reached) w.missed += 1;
  if (w.left > 0) return;
  walks.delete(q.batch);
  if (w.missed) setCaption(walkCaption(w.missed, w.total, w.kind));
}

function arrive(q: Queued, range: Range | null = null): void {
  const step = q.step;
  current = q;
  if (q.hold) startHold(q.hold);
  // A shown control without a label from the model wears its own ("New note").
  const label = step.label ?? (step.state === "show" ? targets.get(step.key)?.label : undefined) ?? null;
  // A walk reports its misses when its last hit is done; one item reached
  // retires whatever the stage said before.
  if (q.walk) walkStep(q, true);
  else setCaption(null);
  // Pointing at words: okuro is at the item's EDITOR, beside the words.
  const quote = step.quote ? { of: step.key, title: step.title ?? null, found: !!range } : null;
  if (range) showQuote(range);
  const at = quote ? `editor:${kindOf(step.key)}` : step.key;
  emit({
    at, state: step.state, label, trip: snap.trip + 1, mark: step.mark ?? null, walk: !!q.walk, ask: null, quote,
    stop: step.stop ?? null,
  });
  if (quote && !range) setCaption(QUOTE_MISSING);
  refreshAsk();
  // A step that unfolds (the page's item → its parts, shell/chat/parts.ts):
  // what its arrival brings comes next, as a walk that never opens a page.
  if (step.then) {
    const batch = ++batchSeq;
    queue.unshift(...step.then().map((s) => ({ step: s, walk: true, batch, ...(q.watch ? { watch: q.watch } : {}) })));
  }
  if (step.state === "show") {
    // A tour's stop that is not its last: shown, then the next (a click
    // moves on at once — dismiss). The last waits for the click.
    if (touring(q)) return dwell(STOP_MS);
    stepTimer = setTimeout(() => copresence.dismiss(), SHOW_MAX_MS);
    return;
  }
  dwell();
}

/** A tour's stop with more to come (it never waits for a click). */
const touring = (q: Queued | null): boolean => !!q?.step.stop && q.step.stop.index < q.step.stop.count - 1;

/** How long the current step stays once landed (STEP_MS; a tour's stop STOP_MS). */
let dwellMs = STEP_MS;

/** The step's dwell: `ms` once the blob has landed beside it (`landed`),
 *  or from now when no layer flies it. Until then the queue waits. */
function dwell(ms = STEP_MS): void {
  dwellMs = ms;
  if (!layers) {
    stepTimer = setTimeout(runNext, ms);
    return;
  }
  const trip = snap.trip;
  landing = trip;
  stepTimer = setTimeout(() => startDwell(trip), LAND_MAX_MS);
}

function startDwell(trip: number): void {
  if (landing !== trip) return;
  landing = null;
  if (stepTimer) clearTimeout(stepTimer);
  stepTimer = setTimeout(runNext, dwellMs);
}

function miss(q: Queued, opened: boolean): void {
  if (q.walk) walkStep(q, false);
  else setCaption(unreachableCaption(q.step, opened));
}

function runNext(): void {
  stepTimer = null;
  landing = null;
  // A new trip: the words okuro was showing are no longer shown.
  clearQuote();
  const q = queue.shift();
  if (!q) {
    // Nothing more, while okuro is SHOWING (a tour whose later stops could not
    // be shown): the one it shows waits for the click, as a last stop does.
    if (snap.state === "show" && snap.at !== null) {
      stepTimer = setTimeout(() => copresence.dismiss(), SHOW_MAX_MS);
      return;
    }
    scheduleHome();
    return;
  }
  if (homeTimer) clearTimeout(homeTimer);
  homeTimer = null;
  const step = q.step;
  // The mark is what okuro touched — it stays even where the row is not
  // shown yet (a note just created appears on the next list refresh).
  if (step.mark) {
    const next = new Map(snap.marks);
    next.set(step.key, step.mark);
    emit({ marks: next });
  }
  if (step.state === "ask" && step.call) asking.set(step.call, step.key);
  // Words to point at are always reached: found, scrolled to, settled. A
  // node panned out of its canvas's box is reached by its canvas (reach).
  const here = step.quote ? null : locate(step.key, step.state);
  if (here && inSight(here) && settled(here)) {
    arrive(q);
    return;
  }
  reaching = true;
  const my = epoch;
  void reach(q, () => my === epoch).then(({ el, opened, range, instead }) => {
    if (my !== epoch) return;
    reaching = false;
    if (el && instead) {
      const atTitle: Queued = { ...q, step: { ...q.step, key: instead, label: undefined } };
      arrive(atTitle);
      setCaption(CONTROL_LOADING);
      lateReach(q, atTitle);
    } else if (el) arrive(q, range ?? null);
    else {
      miss(q, opened);
      runNext();
    }
  });
}

// ── the turn: okuro's mood at home ─────────────────────────────────────

/**
 * AT HOME, OKURO FOLLOWS THE TURN (lib/turn.ts) — not the messages in it:
 *
 *   listen  sent, nothing back yet
 *   answer  its words are streaming
 *   work    between words: a tool runs, a step has ended and the next has not
 *           begun, the model is thinking. `doing` names the running tool in
 *           plain words ("reading your notes…"), else the stage says "working…"
 *   ask     a call waits for the user's answer (the chat's consent dock)
 *   idle    no turn in flight — and ONLY then
 *
 * A step's end (`message_stop`, which claude sends before every tool call) is
 * not the turn's: okuro settles into `work` after STEP_GAP_MS unless the next
 * words, a tool or the turn's end come first. The turn ends on the adapter's
 * marker, a terminal status, an error or the panel closing; a turn whose end
 * never comes (okuro restarted mid-turn) lets go after TURN_SILENCE_MS with no
 * event, no running tool and no question waiting. So BlobRest (OkuroBlob.tsx),
 * which rests only an idle blob, never pauses it while a turn is in flight.
 * Tracked wherever the blob is; shown when it is home.
 */
/** A step ended (or began) and nothing followed this long: okuro is working. */
export const STEP_GAP_MS = 1000;
/** A tool's words stay on the stage at least this long (a quick call would flash). */
export const DOING_DWELL_MS = 1500;

type Phase = Extract<CoState, "listen" | "answer" | "work">;
let turnOpen = false;
let phase: Phase = "listen";
/** Calls running in this turn (drafts by the client's id) → tool and words, newest last. */
const running = new Map<string, { tool: string; words: string }>();
/** The words on the stage while working, and since when. */
let doing: string | null = null;
let doingAt = 0;
let gapTimer: ReturnType<typeof setTimeout> | null = null;
let silenceTimer: ReturnType<typeof setTimeout> | null = null;
let doingTimer: ReturnType<typeof setTimeout> | null = null;

/** A call the gate is asking the user about, still undecided. */
const waitingOnYou = () => [...awaiting].some((id) => !decided.has(id));

function homeState(): CoState {
  if (!turnOpen) return "idle";
  return waitingOnYou() ? "ask" : phase;
}

/** Show the turn's mood — when okuro is home (out on the page, the trip owns it). */
function settleHome(): void {
  if (snap.at !== null) return;
  const state = homeState();
  const words = state === "work" ? doing : null;
  if (state !== snap.state || words !== snap.doing) emit({ state, doing: words });
}

function setPhase(next: Phase): void {
  if (gapTimer) clearTimeout(gapTimer);
  gapTimer = null;
  phase = next;
}

/** After a step's end (or start), okuro is working unless something follows. */
function settleToWork(): void {
  if (gapTimer) clearTimeout(gapTimer);
  gapTimer = setTimeout(() => {
    gapTimer = null;
    if (!turnOpen) return;
    phase = "work";
    settleHome();
  }, STEP_GAP_MS);
}

/** What okuro is doing in plain words, as the stage writes it ("reading your notes…"). */
function wordsFor(event: CoStreamEvent): string {
  // nowPhrase reads a card's tool name and arguments only.
  const phrase = nowPhrase({ tool_name: event.tool_name ?? "", args: event.args ?? {} } as unknown as ToolCard);
  return phrase.charAt(0).toLowerCase() + phrase.slice(1);
}

/** The newest running call's words; a finished call's stay DOING_DWELL_MS. */
function refreshDoing(): void {
  if (doingTimer) clearTimeout(doingTimer);
  doingTimer = null;
  const all = [...running.values()];
  const now = all.length ? all[all.length - 1]!.words : null;
  if (now === null && doing !== null) {
    const left = doingAt + DOING_DWELL_MS - Date.now();
    if (left > 0) {
      doingTimer = setTimeout(() => {
        refreshDoing();
        settleHome();
      }, left);
      return;
    }
  }
  if (now !== doing) {
    doing = now;
    doingAt = Date.now();
  }
}

function touchTurn(): void {
  if (silenceTimer) clearTimeout(silenceTimer);
  silenceTimer = setTimeout(() => {
    silenceTimer = null;
    if (!turnOpen) return;
    // A tool still running or a question still open is not silence.
    if (running.size || waitingOnYou()) return touchTurn();
    closeTurn();
    settleHome();
  }, TURN_SILENCE_MS);
}

function closeTurn(): void {
  for (const t of [gapTimer, silenceTimer, doingTimer]) if (t) clearTimeout(t);
  gapTimer = silenceTimer = doingTimer = null;
  turnOpen = false;
  phase = "listen";
  running.clear();
  doing = null;
}

/** A call's start takes over its draft (by the client's id, else by the tool). */
function startCall(event: CoStreamEvent): void {
  const id = event.call_id;
  if (!id) return;
  const tool = bareToolName(event.tool_name);
  if (event.provider_call_id) running.delete(event.provider_call_id);
  else for (const [draft, r] of running) if (draft !== id && r.tool === tool) running.delete(draft);
  running.delete(id); // a repeated start moves to the newest
  running.set(id, { tool, words: wordsFor(event) });
}

/** At home, the blob's mood follows the turn (see above). */
function homeMood(event: CoStreamEvent): void {
  if (endsTurn(event)) {
    closeTurn();
    settleHome();
    return;
  }
  if (!turnOpen) {
    // A straggler after the end opens nothing; work does (a queued message).
    if (!startsTurn(event)) return;
    turnOpen = true;
    setPhase(event.type === "user_echo" ? "listen" : "work");
  }
  touchTurn();
  switch (event.type) {
    case "token":
      setPhase("answer");
      break;
    case "message_start":
      if (phase === "listen") settleToWork(); // thinking, unless words follow at once
      break;
    case "message_stop":
      settleToWork();
      break;
    case "tool_input_delta":
      if (event.call_id && !running.has(event.call_id)) {
        running.set(event.call_id, { tool: bareToolName(event.tool_name), words: wordsFor(event) });
      }
      setPhase("work");
      break;
    case "tool_call_start":
      startCall(event);
      setPhase("work");
      break;
    case "tool_call_done":
      for (const id of [event.call_id, event.provider_call_id]) if (id) running.delete(id);
      setPhase("work");
      break;
    case "tool_approval_required":
    case "tool_approval_resolved":
      setPhase("work");
      break;
    case "status": // a model warming up (startsTurn)
      if (event.state === "loading") setPhase("work");
      break;
  }
  refreshDoing();
  settleHome();
}

/** A done event knows only its result: give it the arguments its start had. */
function withCallArgs(event: CoEvent): CoEvent {
  if (!event.call_id) return event;
  const rules = CO_TOOLS[bareToolName(event.tool_name)];
  if (event.type === "tool_call_start") {
    if (rules?.some((r) => r.on === "done")) callArgs.set(event.call_id, event.args ?? {});
    return event;
  }
  if (event.type !== "tool_call_done") return event;
  const args = callArgs.get(event.call_id);
  callArgs.delete(event.call_id);
  return args && !event.args ? { ...event, args } : event;
}

/**
 * WRITING IN PLACE. A draft the chat writes into a page — the arguments of a
 * persisting tool as they stream (`tool_input_delta`), or a `ui_stream`
 * begin — sends okuro to that kind's editor, where the text appears, and
 * holds it there until the call is done (or the stream ends). The action
 * router opens the editor; this only follows it.
 */
export function liveSteps(event: CoStreamEvent): { step: CoStep; hold: string }[] {
  if (event.type === "ui_stream" && event.op === "begin" && event.kind) {
    const known = Object.values(ACTION_MAP).some((e) => e.kind === event.kind);
    return known ? [{ step: { key: `editor:${event.kind}`, state: "write" }, hold: `ui:${event.kind}` }] : [];
  }
  if (event.type !== "tool_input_delta" || !event.call_id || liveCalls.has(event.call_id)) return [];
  const entry = ACTION_MAP[bareToolName(event.tool_name)];
  if (!entry?.live) return [];
  liveCalls.set(event.call_id, bareToolName(event.tool_name));
  return [{ step: { key: `editor:${entry.kind}`, state: "write" }, hold: event.call_id }];
}

/**
 * The draft's call STARTS (its arguments are whole): okuro's own id takes
 * over the hold, because the call's done carries okuro's id — and the
 * client's id only when the server knew it (`provider_call_id`). Matched by
 * that id, else by the tool (one draft per kind at a time, live-stream.ts).
 */
function adoptLive(event: CoStreamEvent): void {
  if (event.type !== "tool_call_start" || !event.call_id || !liveCalls.size) return;
  const tool = bareToolName(event.tool_name);
  let draft = [event.provider_call_id, event.call_id].find((id): id is string => !!id && liveCalls.has(id));
  if (!draft) for (const [id, t] of liveCalls) if (t === tool) draft = id;
  if (!draft) return;
  liveCalls.delete(draft);
  const own = event.call_id;
  if (draft === own) return;
  if (holds.has(draft)) {
    clearTimeout(holds.get(draft)!);
    holds.delete(draft);
    startHold(own);
  }
  for (const q of [current, ...queue]) if (q?.hold === draft) q.hold = own;
}

/** How okuro moves the page (react-router's navigate, set by the panel). */
let navigator: ((to: string) => void) | null = null;
/** How okuro answers a waiting call from the page (the session view's own
 *  decide handler — optimistic and first-decision-wins). */
export type CoDecider = (callId: string, decision: "approve" | "deny") => Promise<void>;
let decider: CoDecider | null = null;

const here = () => window.location.pathname + window.location.search;

export const copresence = {
  /** The panel hands over its router so a trip can open the item's page. */
  setNavigator(fn: ((to: string) => void) | null): void {
    navigator = fn;
  },
  /** The open session view hands over its decide handler (null on unmount). */
  setDecider(fn: CoDecider | null): void {
    decider = fn;
  },
  /** Answer a waiting call from the page. Returns whether a session took it.
   *  The buttons go at once; the chat's dock goes with the same decision. */
  async decide(callId: string, decision: "approve" | "deny"): Promise<boolean> {
    if (!decider) return false;
    const prev = decided.get(callId);
    if (prev) clearTimeout(prev);
    decided.set(
      callId,
      setTimeout(() => {
        decided.delete(callId);
        refreshAsk();
      }, DECIDE_WAIT_MS),
    );
    refreshAsk();
    await decider(callId, decision);
    return true;
  },
  /** Open `to` (a route) if a navigator is set. Returns whether it could —
   *  true without moving when the page is already there. */
  navigate(to: string): boolean {
    if (to === here()) return true;
    if (!navigator) return false;
    navigator(to);
    return true;
  },
  subscribe(listener: () => void): () => void {
    listeners.add(listener);
    return () => listeners.delete(listener);
  },
  get(): CoSnapshot {
    return snap;
  },
  setEnabled(on: boolean): void {
    if (on === snap.enabled) return;
    clearAll();
    emit({ enabled: on, at: null, state: "idle", label: null, marks: new Map(), caption: null, ask: null, quote: null, doing: null, stop: null, guide: false });
  },
  /** The panel opened or closed (desktop frame). */
  setOpen(open: boolean): void {
    if (open === snap.open) return;
    if (!open) {
      clearAll();
      emit({ open, at: null, state: "idle", label: null, caption: null, ask: null, quote: null, doing: null, stop: null, guide: false });
      return;
    }
    emit({ open });
  },
  /** A scripted tour makes the side panel okuro's home (`side`), or gives
   *  the chat its home back. Where okuro is out stays as it is. */
  setSide(side: boolean): void {
    if (side !== snap.side) emit({ side });
  },
  /** The layer is (or stops) flying back to the sidebar — the sidebar blob waits. */
  setReturning(returning: boolean): void {
    if (returning !== snap.returning) emit({ returning });
  },
  /** A layer that flies the blob is here; the returned function says it left
   *  (a step still waiting for its landing then dwells from now). */
  attachLayer(): () => void {
    layers += 1;
    let attached = true;
    return () => {
      if (!attached) return;
      attached = false;
      layers -= 1;
      if (!layers && landing !== null) startDwell(landing);
    };
  },
  /** The blob has landed where trip `trip` sent it: that step's dwell starts. */
  landed(trip: number): void {
    landedTrip = trip;
    startDwell(trip);
  },
  /** The last trip that landed (the guide's dwells count from it); with no
   *  layer flying the blob, every trip counts as landed (as `dwell` does). */
  landedTrip(): number {
    return layers ? landedTrip : snap.trip;
  },
  /** shell/chat/guide.ts hands over its ui_guide handler and its aim. */
  onGuide(handle: ((event: CoStreamEvent) => void) | null, aim: ((key: string) => HTMLElement | null) | null): void {
    guideHook = handle;
    guideAim = aim;
  },
  /** A guide takes the blob: what research queued is dropped; nothing else
   *  moves it until `guideRelease`. */
  guideTake(): void {
    if (stepTimer) clearTimeout(stepTimer);
    if (homeTimer) clearTimeout(homeTimer);
    stepTimer = homeTimer = null;
    landing = null;
    queue = [];
    current = null;
    reaching = false;
    epoch += 1;
    clearQuote();
    emit({ guide: true, label: null, ask: null, quote: null, stop: null, mark: null, walk: false });
  },
  /** The guide sends the blob to `key` (null: home), with a line for the stage. */
  guidePlace(key: string | null, caption: string | null = null): void {
    if (!snap.guide) return;
    if (key === null) {
      const state = homeState();
      emit({ at: null, state, doing: state === "work" ? doing : null, label: null, trip: snap.trip + 1 });
    } else if (key !== snap.at || snap.state !== "show") {
      emit({ at: key, state: "show", label: null, trip: snap.trip + 1 });
    }
    setCaption(caption);
  },
  /** The guide is over: okuro goes home and research may move it again. */
  guideRelease(): void {
    if (!snap.guide) return;
    emit({ guide: false });
    setCaption(null);
    goHome();
  },
  /** A SCRIPTED TOUR moves on (shell/tour/driver.ts): what the last step
   *  queued — a walk's remaining parts, a show waiting for its click — is
   *  dropped and okuro comes home. The page walk's turn memory starts afresh,
   *  as the user's next message would start it (parts.ts), so the next step
   *  may walk this page again; no turn opens (the mood at home stays). A
   *  guide owns the blob: it is not recalled from under it. */
  recall(): void {
    if (snap.guide) return;
    for (const t of [stepTimer, homeTimer]) if (t) clearTimeout(t);
    stepTimer = homeTimer = null;
    landing = null;
    queue = [];
    current = null;
    reaching = false;
    epoch += 1;
    walks.clear();
    partsOn({ type: "user_echo" });
    if (snap.at !== null || snap.state === "show") goHome();
    else clearQuote();
  },
  /** The user clicked while okuro was showing something: it goes home. */
  dismiss(): void {
    if (snap.state !== "show" || snap.guide) return;
    if (stepTimer) clearTimeout(stepTimer);
    stepTimer = null;
    if (queue.length) runNext();
    else goHome();
  },
  /** The user sent a message — act on what follows (replays never move it). */
  arm(): void {
    armed = true;
  },
  /** The panel's session changed (a new one, none after /new, another
   *  provider): a fresh seq line, and the old session's turn is not
   *  okuro's any more. The same id (a reattach) changes nothing. */
  setSession(id: string | null): void {
    if (id === session) return;
    session = id;
    seqs.reset();
    closeTurn();
    settleHome();
  },
  handle(event: CoStreamEvent): void {
    // A late event of a session the panel has left (its stream still closing).
    if (session && event.session_id && event.session_id !== session) return;
    // New once, in any order (lib/seq-gate.ts: the server can send 27 before 26).
    if (typeof event.seq === "number" && !seqs.fresh(event.seq)) return;
    if (!armed || !snap.enabled || !(snap.open || snap.side)) return;
    if (event.type === "tool_approval_required" && event.call_id) {
      awaiting.add(event.call_id);
      refreshAsk();
    }
    if (event.type === "tool_approval_resolved" || event.type === "tool_call_done") {
      settle(event.call_id, event.provider_call_id);
    }
    // A watched call that failed (refused, errored) is not research after all:
    // the items it named and okuro has not reached yet are not visited.
    if (event.type === "tool_call_done" && event.call_id && !OK_OUTCOMES.has(String(event.outcome ?? ""))) {
      const gone = queue.filter((q) => q.watch === event.call_id);
      queue = queue.filter((q) => q.watch !== event.call_id);
      for (const q of gone) if (q.walk) walkStep(q, true);
      // …and the turn forgets them, so the call's retry visits them once.
      forgetWatched(event.call_id, gone.map((q) => q.step.key));
    }
    if (event.type === "ui_stream" && event.op === "end" && event.kind) releaseHold(`ui:${event.kind}`);
    adoptLive(event);
    if (event.type === "user_echo" && !snap.guide) setCaption(null);
    homeMood(event);
    if (event.type === "ui_guide") {
      guideHook?.(event);
      return;
    }
    // A guide owns the blob: research does not send it anywhere meanwhile.
    if (snap.guide) return;
    const batch = ++batchSeq;
    let fresh: Queued[] = stepsFor(withCallArgs(event)).map((step) => ({
      step,
      walk: step.mark === "seen",
      batch,
      ...(step.state === "ask" && step.call
        ? { hold: step.call, tool: bareToolName(event.tool_name), args: event.args ?? {} }
        : {}),
    }));
    for (const { step, hold } of liveSteps(event)) fresh.push({ step, walk: false, batch, hold });
    for (const step of watchSteps(event)) fresh.push({ step, walk: step.mark === "seen", batch, watch: event.call_id ?? "?" });
    // Each item is READ once a turn (owner: "it jumped two times to the
    // title"). Reading the page's own item walks none of its parts by itself
    // (owner 2026-11-06): what the research reads leads okuro (watch.ts).
    fresh = fresh.filter((q) => q.watch || !(q.step.state === "read" && q.step.mark === "read") || firstReadThisTurn(q.step.key));
    for (const step of partsOn(event)) fresh.push({ step, walk: true, batch, watch: event.call_id ?? "?" });
    if (!fresh.length) return;
    const walking = fresh.filter((q) => q.walk);
    if (walking.length) walks.set(batch, { left: walking.length, total: walking.length, missed: 0, kind: kindOf(walking[0]!.step.key) });
    queue.push(...fresh);
    if (reaching) return;
    // A tour still going is not cut short: what came after it waits its turn.
    if (snap.state === "show" && touring(current)) return;
    if (!stepTimer || snap.state === "show") {
      if (snap.state === "show") copresence.dismiss();
      else runNext();
    }
  },
  /** Tests only. */
  _reset(): void {
    clearAll();
    // The turn's memory (what okuro read, the parts it walked) goes too.
    _resetWatch();
    _resetParts();
    armed = false;
    seqs.reset();
    session = null;
    landedTrip = -1;
    snap = { ...EMPTY, marks: new Map() };
    for (const l of listeners) l();
  },
};

/** True while the layer flies okuro — in the chat, or home in the side panel
 *  for a tour — so the sidebar's own blob steps aside: one okuro, never two. */
export function useOkuroAway(): boolean {
  return useSyncExternalStore(copresence.subscribe, () => snap.enabled && (snap.open || snap.side || snap.returning));
}

// ── targets ───────────────────────────────────────────────────────────

interface Target {
  el: HTMLElement;
  label?: string;
  /** The other names tools use for this item (a card's "GPU0", its model):
   *  the watch matches them like the label (shell/chat/watch.ts). */
  aliases?: readonly string[];
  /** An editor: the entity it has open (`note:<id>`, `note:new`). */
  shows?: string | null;
  /** An editor: where its text ends right now (okuro writes beside it). */
  spot?: (el: HTMLElement) => DOMRect | null;
  /** An editor: the element its text is in (okuro points at words there). */
  text?: (el: HTMLElement) => Element | null;
}

const targets = new Map<string, Target>();

/** Tests only: register an element without rendering a component. */
export function registerForTest(key: string, el: HTMLElement, label?: string, editor?: Pick<Target, "shows" | "spot" | "text">): void {
  targets.set(key, { el, label, ...editor });
}

/** The registered element of an entity, if it is ON SCREEN (`shown`) — the
 *  one predicate every reader uses (locate, listPoints, this). */
export function targetElement(key: string): HTMLElement | null {
  const t = targets.get(key);
  return t && shown(t.el) ? t.el : null;
}

/**
 * ON SCREEN FOR THE USER, not merely mounted. The shell keeps every bar's pane
 * mounted (Law 3): a page the user left still has its rows, laid out, inside a
 * bar collapsed to zero width — `inert` at rest, clipped while it slides. So a
 * row counts only when it is laid out, visible, outside any `inert` subtree,
 * and no clipping ancestor is collapsed to nothing. A row merely scrolled out
 * of its list still counts: the layer scrolls it into view.
 */
const CLIPS = /hidden|clip|auto|scroll/;

export function shown(el: HTMLElement): boolean {
  if (!el.isConnected) return false;
  // `data-okuro-skip` on an element or any wrapper: a control okuro must never
  // point at (cosmetic, debug). It is how the unregistered-control gate
  // (shell/tests/ui-controls-gate.test.ts) is told "this one is deliberate".
  if (el.closest("[data-okuro-skip]")) return false;
  const r = el.getBoundingClientRect();
  if (!(r.width > 0 || r.height > 0)) return false;
  if (el.closest("[inert]")) return false;
  if (typeof el.checkVisibility === "function" && !el.checkVisibility({ visibilityProperty: true })) return false;
  for (let a = el.parentElement; a && a !== document.body; a = a.parentElement) {
    const st = getComputedStyle(a);
    if (!CLIPS.test(`${st.overflow} ${st.overflowX} ${st.overflowY}`)) continue;
    const ar = a.getBoundingClientRect();
    if (ar.width < 1 || ar.height < 1) return false;
  }
  return true;
}

/**
 * The band of the window (top/bottom, px) where `el` can be seen: the window, narrowed by every
 * ancestor that clips vertically (the CLIPS rule `shown()` uses). A row below its list's clip edge
 * is inside the window and still out of sight — "in view" is decided against this band, never the
 * window alone (measured 2026-11-27: Notes' list ends above the Dock, and okuro landed on rows
 * clipped under it because the window said they were in view).
 */
export function clipBand(el: HTMLElement): { top: number; bottom: number } {
  let top = 0;
  let bottom = window.innerHeight;
  for (let a = el.parentElement; a && a !== document.body; a = a.parentElement) {
    if (!CLIPS.test(getComputedStyle(a).overflowY)) continue;
    const ar = a.getBoundingClientRect();
    top = Math.max(top, ar.top);
    bottom = Math.min(bottom, ar.bottom);
  }
  return { top, bottom };
}

/**
 * Where okuro goes for `key` in `state`, or null when nothing on screen
 * shows it. A write goes to the editor that has the item open (the text
 * appears there); anything else to its row, else to an editor showing it
 * (an archived note opened in the editor has no row).
 */
export function locate(key: string, state: CoState = "read"): HTMLElement | null {
  const own = targets.get(key);
  if (key.startsWith("editor:")) return own && shown(own.el) ? own.el : null;
  const editor = editorShowing(key);
  if (state === "write" && editor) return editor;
  if (own && shown(own.el)) return own.el;
  return editor;
}

/** Where the BLOB sits for `key`: the guide's aim while it placed it there (a
 *  group's member, the control that confirms a pick), else `locate`. The scan
 *  stays on `locate` — the box the control belongs to. */
export function aimAt(key: string, state: CoState = "read"): HTMLElement | null {
  return (snap.guide ? guideAim?.(key) : null) ?? locate(key, state);
}

/** The label a page registered for `el`, or for a target inside it (a
 *  canvas node's own) — never a container's around it (a menu's name is not
 *  its item's). */
export function targetLabel(el: Element): string | null {
  for (const t of targets.values()) if (t.label && (t.el === el || el.contains(t.el))) return t.label;
  return null;
}

/** The editor that has `key` open, if it is on screen. */
export function editorShowing(key: string): HTMLElement | null {
  const ed = targets.get(`editor:${kindOf(key)}`);
  return ed && ed.shows === key && shown(ed.el) ? ed.el : null;
}

/** Where okuro sits in an editor, if `el` is a registered one: beside the
 *  words it is pointing at, else where its text ends. */
export function spotOf(el: HTMLElement): DOMRect | null {
  for (const [key, t] of targets) {
    if (t.el === el && key.startsWith("editor:")) return quoteRect(el) ?? t.spot?.(el) ?? null;
  }
  return null;
}

/** The rect of the end of the last text inside `container` — the line being
 *  written. Empty: the start of the container. */
export function textEndRect(container: Element | null): DOMRect | null {
  if (!container) return null;
  const walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT);
  let last: Node | null = null;
  for (let n = walker.nextNode(); n; n = walker.nextNode()) if (n.textContent?.trim()) last = n;
  if (last && typeof document.createRange === "function") {
    const range = document.createRange();
    range.selectNodeContents(last);
    const rects = typeof range.getClientRects === "function" ? range.getClientRects() : null;
    const r = rects && rects.length ? rects[rects.length - 1] : null;
    if (r && (r.width || r.height)) return r;
  }
  const c = container.getBoundingClientRect();
  return { x: c.left, y: c.top, left: c.left, top: c.top, right: c.left, bottom: c.top, width: 0, height: 0, toJSON: () => ({}) };
}

/** Every labelled `ui:` control on screen right now, chrome included, except
 *  the chat panel's own (`ui:chat.*`) — in registration order. */
function shownControls(): { id: string; title: string }[] {
  const out: { id: string; title: string }[] = [];
  for (const [key, t] of targets) {
    if (!key.startsWith("ui:") || key.startsWith("ui:chat.") || !t.label || !shown(t.el)) continue;
    out.push({ id: key, title: t.label });
  }
  return out;
}

/** The PAGE's labelled controls on screen right now — the view packet's
 *  `points`. A control of a page the user left (mounted, inert, in a collapsed
 *  bar) is not one the agent can show (measured by co-pages: Inbox controls
 *  offered on the Files page). Chrome beside every page is not the page's
 *  either: every control okuro's manual files on the panel (`manualIsChrome`:
 *  the chat's, the corner's, the sidebar's, the topic bar, read aloud) is in
 *  the manual (ui_manual, which `ui_point` checks), not in every packet. That
 *  rule read `ui:chat.*` alone until 2026-11-20, so chrome registered since
 *  2026-11-13 (the corner's read aloud, e63ec596d; the tour's corner, sidebar
 *  and topic-bar ids, 2026-11-17) joined every packet AHEAD of the page's own
 *  controls — they mount first — ten of its 20 places by 2026-11-20. */
export function listPoints(): { id: string; title: string }[] {
  return shownControls().filter((p) => !manualIsChrome(p.id)).slice(0, 20);
}

/** The label a shown control was registered with — the page's own name for
 *  it, chrome included (what the stage says while okuro shows it). */
export function controlTitle(key: string): string | null {
  return shownControls().find((p) => p.id === key)?.title ?? null;
}

/** The ITEMS a page registered that are on screen right now — rows and
 *  cards (`<kind>:<id>`), never its controls (`ui:`), its title (`page:`) or
 *  editors. The watch
 *  (shell/chat/watch.ts) reads them with their ids. */
export function listTargets(): { key: string; el: HTMLElement; label?: string; aliases?: readonly string[] }[] {
  const out: { key: string; el: HTMLElement; label?: string; aliases?: readonly string[] }[] = [];
  for (const [key, t] of targets) {
    if (key.startsWith("ui:") || key.startsWith("editor:") || key.startsWith("page:") || !shown(t.el)) continue;
    out.push({ key, el: t.el, label: t.label, aliases: t.aliases });
  }
  return out;
}

/** What a row's mark pill says (`<CoMark>`). */
export const CO_MARK_LABEL: Readonly<Record<CoMark, string>> = { seen: "seen", read: "read", new: "new", ask: "asks" };

type TargetRef = (el: HTMLElement | null) => () => void;

function targetRef(key: string, entry: Omit<Target, "el">): TargetRef {
  return (el) => {
    if (el) targets.set(key, { el, ...entry });
    return () => {
      if (targets.get(key)?.el === el) targets.delete(key);
    };
  };
}

/**
 * A callback ref that makes an element reachable for the blob — for a row
 * rendered inline in a list, which has no component of its own to hold a
 * hook. Detaching removes exactly this element, never a newer one that took
 * the key meanwhile.
 */
export function coTargetRef(key: string, label?: string, aliases?: readonly string[]): TargetRef {
  return targetRef(key, { label, ...(aliases?.length ? { aliases } : {}) });
}

/** The mark okuro left on an entity, live (null while switched off). */
export function useCoMark(key: string): CoMark | null {
  return useSyncExternalStore(copresence.subscribe, () => (snap.enabled ? snap.marks.get(key) ?? null : null));
}

/** A page's object or control, made reachable for the blob. */
export function useCopresenceTarget(key: string, label?: string, aliases?: readonly string[]): {
  ref: TargetRef;
  mark: CoMark | null;
} {
  // By value: a fresh array with the same names keeps the same ref.
  const names = (aliases ?? []).filter(Boolean).join("\u0001");
  const ref = useMemo(() => coTargetRef(key, label, names ? names.split("\u0001") : undefined), [key, label, names]);
  return { ref, mark: useCoMark(key) };
}

/**
 * A page's editor for one kind (`editor:<kind>`): `shows` is the entity it
 * has open, `spot` where its text ends (read every follow tick, so the blob
 * moves down with the text). okuro writes here, not on the row.
 */
export function useCopresenceEditor(
  kind: string,
  shows: string | null,
  spot?: (el: HTMLElement) => DOMRect | null,
  text?: (el: HTMLElement) => Element | null,
): TargetRef {
  const key = `editor:${kind}`;
  const ref = useMemo(() => targetRef(key, { shows }), [key, shows]);
  // The latest spot and text, after the ref attached (they close over the page's state).
  useEffect(() => {
    const t = targets.get(key);
    if (t && t.shows === shows) {
      t.spot = spot;
      t.text = text;
    }
  });
  return ref;
}

// ── revealers ─────────────────────────────────────────────────────────

/**
 * A page's way to make one of its items visible: expand its folder, switch
 * the view to one that lists it. Resolves true when the item is (or is about
 * to be) shown, false when this page cannot show it. Idempotent — it may be
 * asked again while the store waits. Never clears what the user typed.
 */
export type CoRevealer = (id: string) => boolean | Promise<boolean>;

const revealers = new Map<string, Set<CoRevealer>>();
/** Bumps when a revealer comes or goes (a page that just opened has one). */
let revealersRev = 0;

/** Register a revealer for `kind` (several parts of a page may each have one). */
export function registerRevealer(kind: string, fn: CoRevealer): () => void {
  let set = revealers.get(kind);
  if (!set) revealers.set(kind, (set = new Set()));
  set.add(fn);
  revealersRev += 1;
  return () => {
    set.delete(fn);
    revealersRev += 1;
  };
}

/** A page's revealer for `kind`, registered while it is mounted. The latest
 *  `fn` is called, so it may close over the page's current state. */
export function useCopresenceRevealer(kind: string, fn: CoRevealer): void {
  const fnRef = useRef(fn);
  // Only the pane on screen reveals: a page the user left stays mounted, and
  // opening a folder there would show nothing (the store opens its page).
  const active = useIsPaneActive();
  useEffect(() => {
    fnRef.current = fn;
  });
  useEffect(() => (active ? registerRevealer(kind, (id) => fnRef.current(id)) : undefined), [kind, active]);
}

function withTimeout<T>(p: T | Promise<T>, ms: number, fallback: T): Promise<T> {
  return new Promise((resolve) => {
    const t = setTimeout(() => resolve(fallback), ms);
    Promise.resolve(p).then(
      (v) => {
        clearTimeout(t);
        resolve(v);
      },
      () => {
        clearTimeout(t);
        resolve(fallback);
      },
    );
  });
}

/** Ask this page's revealers for `kind` to show `id`. True = one did. */
async function revealHere(kind: string, id: string): Promise<boolean> {
  for (const fn of [...(revealers.get(kind) ?? [])]) {
    let ok: boolean;
    try {
      ok = await withTimeout(fn(id), REVEAL_WAIT_MS, false);
    } catch {
      ok = false; // a revealer that throws cannot show it
    }
    if (ok) return true;
  }
  return false;
}

/** Poll `find` until it answers, `ms` pass, or the trip is called off. A
 *  revealer that registers meanwhile (the opened page) is asked once. */
function waitFor<T>(
  find: () => T | null,
  ms: number,
  alive: () => boolean,
  reveal?: () => Promise<boolean>,
): Promise<T | null> {
  return new Promise((resolve) => {
    const t0 = Date.now();
    let seenRev = revealersRev;
    const tick = () => {
      if (!alive()) return resolve(null);
      const el = find();
      if (el || Date.now() - t0 >= ms) return resolve(el);
      if (reveal && revealersRev !== seenRev) {
        seenRev = revealersRev;
        void reveal();
      }
      setTimeout(tick, POLL_MS);
    };
    tick();
  });
}

/** The words of a quote step in the editor that has its item open. */
function quoteIn(key: string, quote: string): { el: HTMLElement; range: Range | null } | null {
  const el = editorShowing(key);
  if (!el) return null;
  const root = targets.get(`editor:${kindOf(key)}`)?.text?.(el) ?? el;
  return { el, range: findQuote(root, quote) };
}

/**
 * POINTING AT LINES (see the header): the editor that has the item open —
 * opening the item's page when it is not — then the words in it. A note just
 * opened is still loading its text: the words get the same wait as the page.
 */
async function reachQuote(q: Queued, alive: () => boolean): Promise<Reached> {
  const { key, quote = "" } = q.step;
  let opened = false;
  if (!editorShowing(key)) {
    const kind = kindOf(key);
    const route = routeOf(kind, key.slice(kind.length + 1));
    if (!route || !copresence.navigate(route)) return { el: null, opened: false };
    opened = true;
    if (!(await waitFor(() => editorShowing(key), NAV_WAIT_MS, alive))) return { el: null, opened };
  }
  const found = await waitFor(() => (quoteIn(key, quote)?.range ? quoteIn(key, quote) : null), opened ? NAV_WAIT_MS : REVEAL_WAIT_MS, alive);
  const at = found ?? quoteIn(key, quote);
  if (!at) return { el: null, opened };
  if (at.range && alive()) await revealQuote(at.range, at.el, alive);
  return { el: at.el, opened, range: at.range };
}

interface Reached {
  el: HTMLElement | null;
  opened: boolean;
  /** A quote step: the words, when they were found. */
  range?: Range | null;
  /** okuro landed on this instead (the page of a control that did not show). */
  instead?: string;
}

/** okuro waits at the title of a control's page (`atTitle`) while the page
 *  loads; the moment the control mounts it goes there — unless the user
 *  dismissed the show, a new trip began, or the show ran out. */
function lateReach(q: Queued, atTitle: Queued): void {
  const my = epoch;
  const t0 = Date.now();
  const tick = () => {
    if (my !== epoch || current !== atTitle) return;
    if (locate(q.step.key, q.step.state)) {
      if (stepTimer) clearTimeout(stepTimer);
      stepTimer = null;
      arrive(q);
      return;
    }
    if (Date.now() - t0 < SHOW_MAX_MS) setTimeout(tick, REVEAL_POLL_MS);
  };
  setTimeout(tick, REVEAL_POLL_MS);
}

/** Where `kind:id` lives: the item's page, or — for a control or a page —
 *  okuro's manual. */
function routeOf(kind: string, id: string): string | null {
  return (CO_ROUTES as Partial<Record<string, (id: string) => string>>)[kind]?.(id) ?? manualRoute(`${kind}:${id}`);
}

/** A canvas gets this long to pan to a node (a ~0.45 s move, twice if the
 *  page set its own viewport meanwhile — a flow just opened does at 60 ms). */
export const PAN_WAIT_MS = 2000;
/** A node on ANOTHER page: its canvas page gets this long to open, draw the
 *  document and settle before okuro gives up (measured on the dev server: the
 *  40-node flow drew its nodes 5.9 s after the route changed). */
export const CANVAS_NAV_WAIT_MS = 8000;

/**
 * `locate` IN SIGHT: a node on a canvas counts once its canvas shows it —
 * until then this asks the canvas to pan there (at most three times: a page
 * that just opened sets its own viewport once more) and answers null while the
 * pan runs, so okuro lands where the node ENDS UP. Anything else: `locate`.
 */
function sightFinder(key: string, state: CoState): () => HTMLElement | null {
  let panning = false;
  let tries = 0;
  return () => {
    const el = locate(key, state);
    // A page still placing its canvas (fit, then its saved viewport) would
    // move the node again after okuro landed or panned: wait for it.
    if (!el || panning || !settled(el)) return null;
    if (inSight(el)) return el;
    if (tries < 3 && onCanvas(el)) {
      tries += 1;
      panning = true;
      void bringIntoSight(el).finally(() => {
        panning = false;
      });
    }
    return null;
  };
}

/** Steps 2–4 of REACH (see the header) for a step not on screen. */
async function reach(q: Queued, alive: () => boolean): Promise<Reached> {
  if (q.step.quote) return reachQuote(q, alive);
  const { key, state } = q.step;
  const find = sightFinder(key, state);
  // An editor the action router is opening right now: wait for it.
  if (key.startsWith("editor:")) return { el: await waitFor(find, NAV_WAIT_MS, alive), opened: false };
  // HIDDEN HERE ON A CANVAS: the node is on this page, panned away — its
  // canvas brings it into sight (a pan, never a scroll, never a save).
  const there = locate(key, state);
  if (there && onCanvas(there)) {
    const el = await waitFor(find, PAN_WAIT_MS, alive);
    if (el || !alive()) return { el, opened: false };
  }
  const kind = kindOf(key);
  const id = key.slice(kind.length + 1);
  const reveal = () => revealHere(kind, id);
  if (await reveal()) {
    const el = await waitFor(find, REVEAL_WAIT_MS, alive);
    if (el || !alive()) return { el, opened: false };
  }
  // A walk, a watched call and a tour's later stops never open a page.
  if (!alive() || q.walk || q.watch || (q.step.stop?.index ?? 0) > 0) return { el: null, opened: false };
  const route = routeOf(kind, id);
  if (!route || !copresence.navigate(route)) return { el: null, opened: false };
  // A canvas page loads its document, measures, fits and places it before a
  // node can be shown — and then its canvas pans there.
  const el = await waitFor(find, kind === "node" ? CANVAS_NAV_WAIT_MS : NAV_WAIT_MS, alive, reveal);
  if (el || !alive()) return { el, opened: true };
  // The control's page is open but the control is not on it: its title.
  const page = manualPageOf(key);
  const title = page ? locate(page) : null;
  return title ? { el: title, opened: true, instead: page! } : { el: null, opened: true };
}
