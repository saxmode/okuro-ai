// SPDX-License-Identifier: Apache-2.0
/**
 * THE GUIDE — okuro runs a manual inside the app (owner ruling 2026-11-08,
 * docs/research/okuro-guide-2026-11-07: look B "step card", runtime HYBRID).
 *
 *   "how do I add another model onboarding task on the list?" — okuro finds
 *   the page, explains it in ~3 s, goes where the user has to do something,
 *   understands what they did, then the next element, and so on.
 *
 * HYBRID. The model plans ONCE: one `ui_guide` call (a how-to from okuro's
 * manual, ui_manual.json, or its own steps) arrives here as one event with the
 * whole plan. THIS PAGE runs it with no model turn between steps:
 *
 *   going     open the page (the first step's, or the item `open` names) and
 *             wait for it — "still loading…" in the card, never a silent fail
 *   overview  the page's main parts in order, one plain line each, ~3 s,
 *             skippable (Skip, or just start: a click ends it)
 *   step      okuro beside the control; the card says "2 of 4 · what to do";
 *             it waits for the user's REAL input on that control — a click,
 *             a pick, typing, a sent form — reads WHAT they did (which model,
 *             the quality, the name typed) and says it back ("✓ …"), then the
 *             next step. It never clicks or types for the user.
 *   done      a closing line from the plan and what the user did
 *
 * RE-RESOLVED AFTER EVERY ACTION. Steps are keys (`ui:produce.try`), never
 * elements: a page that replaces its controls in place (Produce's Try →
 * licence → quality → downloads → Start) is found again each tick. A step the
 * page does not show is skipped when it is `optional` and a later step shows
 * (a one-version model has no quality question); one that vanished after an
 * off-plan action (Cancel, Back) or whose previous step is still there (a
 * wrong password) goes back to the step the page shows. A page still loading
 * says so and waits (LOAD_MAX_MS) before okuro is asked.
 *
 * GROUPS. A step may target a GROUP the page registered (`ui:produce.try`:
 * twenty-five identical Try buttons): the container is the target, its
 * members carry `data-okuro-member="<key>"` (or the container names them,
 * `data-okuro-members="<css>"`; a pick's members are its radios / options /
 * menu items). The member the user used is read — `data-okuro-value`, the
 * label it registered, its words — so okuro knows WHICH row.
 *
 * OFF-PLAN. A click anywhere else on the page is answered in the same card
 * ("That's “Filter”. Try is here.") — no model turn. Leaving the page pauses
 * the guide: Continue takes the user back. Esc or Stop ends it at any time.
 *
 * RESULTS BACK TO OKURO, two channels:
 *   - every finished step — the view packet's `guide` (`guidePacket`), which
 *     the panel posts on change: the next turn's view block (and ui_context)
 *     says where the user is and what each step got. No model turn.
 *   - ONE turn when the guide ends (done / stopped) or gets stuck: a short
 *     structured note (`<okuro-guide …>`) sent with origin "guide", which the
 *     chat shows as okuro's note, never as the user's words (`setReporter`).
 *
 * The blob is copresence.ts's (`guideTake` / `guidePlace` / `guideRelease`);
 * the card is drawn by the layer (shell/components/GuideCard.tsx).
 */
import { useSyncExternalStore } from "react";
import { CO_ROUTES, CO_KINDS, type CoKind } from "./copresence-tools";
import { copresence, locate, shown, targetLabel, type CoStreamEvent } from "./copresence";
import { inSight, onCanvas, bringIntoSight } from "./canvas";
import { MANUAL, manualRoute } from "./manual";

// ── the plan (mirrored in bridge/mcp_tools.py _ui_guide) ──────────────

/** A plan has at most this many steps — the server's `_UI_GUIDE_MAX_STEPS`. */
export const GUIDE_MAX_STEPS = 8;
/** What a step waits for — the server's `_UI_GUIDE_WAITS`. */
export const GUIDE_WAITS = ["click", "choose", "input", "submit", "none"] as const;
export type GuideWait = (typeof GUIDE_WAITS)[number];

export interface GuideStep {
  /** What the user does there, in plain words (the card's bold line). */
  do: string;
  /** `ui:<page>.<control>` | `page:<id>` | an item (`flow:<id>` …). */
  target: string;
  wait: GuideWait;
  /** What okuro says once it is done; {value} / {detail} = what the user did. */
  ack?: string;
  /** One more plain line under the instruction. */
  why?: string;
  /** choose / input: the control that confirms it (Next, Add person). */
  submit?: string;
  /** Skipped when the page does not show it and a later step shows. */
  optional?: boolean;
}

export interface GuidePlan {
  id: string;
  title: string;
  howto?: string;
  /** An item to open first (`flow:<id>`): the how-to works on an open one. */
  open?: string;
  overview: { target: string; say: string }[];
  steps: GuideStep[];
  /** The closing line; {1}…{n} = what the user did at step n. */
  done?: string;
}

export type GuideStatus = "running" | "away" | "stopped" | "done" | "stuck";

export interface GuideResult {
  n: number;
  /** What okuro understood (the ack it said), null when nothing to say. */
  got: string | null;
  skipped?: boolean;
}

export type GuideButton = "back" | "skip" | "next" | "stop" | "continue" | "close";

/** What the card shows (GuideCard, in the co-presence layer). */
export interface GuideCardView {
  mode: "going" | "overview" | "step" | "away" | "done" | "stuck";
  /** "Step 2 of 4" · "This page · 1 of 3" · "Done". */
  top: string;
  dots: { count: number; at: number; all?: boolean } | null;
  /** ✓ what okuro understood from the user's last input. */
  ack: string | null;
  /** An answer to something off the plan ("That's “Filter”."). */
  lead: string | null;
  doing: string;
  why: string | null;
  buttons: GuideButton[];
  tone: "warn" | "ok" | null;
  /** The key okuro is at (the card hangs off it) — null: home. */
  at: string | null;
}

export interface GuideSnapshot {
  plan: GuidePlan | null;
  status: GuideStatus | null;
  index: number;
  results: GuideResult[];
  card: GuideCardView | null;
  /** Bumps on every change (the panel re-posts its view packet). */
  rev: number;
}

// ── timing ─────────────────────────────────────────────────────────────

/** One tick of the machine: targets are re-resolved this often. */
export const TICK_MS = 120;
/** The overview lasts about this long (owner: "explains the page in 3
 *  seconds"): each part gets its share from when okuro is SENT there — it
 *  glides from part to part, it does not stop to land at each (measured:
 *  waiting for every landing made four parts 6.6 s). */
export const OVERVIEW_BUDGET_MS = 3000;
/** No part is shown shorter or longer than these. */
export const OVERVIEW_MIN_MS = 650;
export const OVERVIEW_MAX_MS = 1400;
/** A step the page has not shown yet says "still loading…" after this long. */
export const LOADING_SAY_MS = 1200;
/** …and okuro is asked only after this long (a slow list took 31–39 s). */
export const LOAD_MAX_MS = 60_000;
/** An optional step the page does not show is skipped after this long, when a later one shows. */
export const SKIP_GRACE_MS = 700;
/** After an off-plan action, a step whose control is gone goes back this soon. */
export const BACK_AFTER_OFF_MS = 1500;
/** A step whose control never came while the previous one is still there goes back. */
export const BACK_AFTER_PREV_MS = 2500;
/** Typing into a field with nothing to confirm it is done after this pause. */
export const INPUT_IDLE_MS = 2500;
/** An off-plan answer stays in the card this long. */
export const LEAD_MS = 4000;
/** The closing card stays this long before okuro goes home. */
export const DONE_SHOW_MS = 4500;
/** Stuck: the card says so this long before okuro goes home (the chat answers). */
const STUCK_SHOW_MS = 4000;

// ── pure helpers (tested) ──────────────────────────────────────────────

const clip = (s: string, n: number) => (s.length > n ? `${s.slice(0, n - 1).trimEnd()}…` : s);
const words = (s: string | null | undefined) => (s ?? "").replace(/\s+/g, " ").trim();

/** An ack template filled with what the user did; separators left dangling go. */
export function fillAck(template: string, value: string | null, detail: string | null): string {
  const out = template
    .replace(/\{value\}/g, value ?? "")
    .replace(/\{detail\}/g, detail ?? "")
    .replace(/“”|""/g, "")
    .replace(/(\s*[·—–-]\s*)+$/u, "")
    .replace(/^(\s*[·—–-]\s*)+/u, "")
    .replace(/\s*·\s*·\s*/g, " · ")
    .trim();
  return out || "Done";
}

/** The closing line: the plan's (its {n} filled with what step n got), else a plain one. */
export function doneText(plan: GuidePlan, values: readonly (string | null)[]): string {
  if (plan.done) {
    let missing = false;
    const text = plan.done.replace(/\{(\d)\}/g, (_m, d: string) => {
      const v = values[Number(d) - 1];
      if (!v) missing = true;
      return v ?? "";
    });
    if (!missing) return text;
  }
  return `Done: ${plan.title.charAt(0).toLowerCase()}${plan.title.slice(1)}.`;
}

/** The note that wakes okuro once: what the user did, step by step. Plain
 *  text, short; the chat shows it as okuro's note (origin "guide"). */
export function reportNote(
  plan: GuidePlan,
  status: Exclude<GuideStatus, "running" | "away">,
  index: number,
  results: readonly GuideResult[],
  extra?: string,
): string {
  const attr = (s: string) => s.replace(/"/g, "'");
  const lines = [
    `<okuro-guide id="${plan.id}" status="${status}" step="${Math.min(index + 1, plan.steps.length)}/${plan.steps.length}" title="${attr(plan.title)}">`,
  ];
  plan.steps.forEach((st, i) => {
    const r = results[i];
    const got = r ? (r.skipped ? "skipped (not shown)" : r.got ?? "done") : i === index ? (status === "stuck" ? "stuck here" : status === "stopped" ? "stopped here" : "—") : "not reached";
    lines.push(`${i + 1}. ${st.do} → ${got}`);
  });
  if (extra) lines.push(extra);
  lines.push("</okuro-guide>");
  return lines.join("\n");
}

/** `pathname` + the `view` parameter: the address a step's page is known by. */
export function routeKey(path: string): string {
  const [p, q = ""] = path.split("?");
  const view = new URLSearchParams(q).get("view");
  return `${p}${view ? `?view=${view}` : ""}`;
}

/** Where `key` lives, as a route: okuro's manual for a control or a page, an
 *  item kind's own page. Null: it has none (shows only after another step). */
export function routeFor(key: string): string | null {
  const kind = key.slice(0, Math.max(0, key.indexOf(":")));
  if (kind === "ui" || kind === "page") return manualRoute(key);
  if ((CO_KINDS as readonly string[]).includes(kind)) return CO_ROUTES[kind as CoKind](key.slice(kind.length + 1));
  return null;
}

const CONTROLS = new Map(MANUAL.controls.map((c) => [c.id, c]));
const PAGES = new Map<string, string>();
for (const p of MANUAL.pages) {
  PAGES.set(p.id, p.title);
  for (const s of p.sections) PAGES.set(`${p.id}.${s.id}`, `${p.title} › ${s.title}`);
}

/** What a target is called, for the card ("Try is here"). */
export function nameOfTarget(key: string): string {
  if (key.startsWith("ui:")) return CONTROLS.get(key)?.label ?? "It";
  if (key.startsWith("page:")) return PAGES.get(key.slice(5)) ?? "This page";
  return "It";
}

/** The page title a control's step waits at while the page loads. */
function pageOfTarget(key: string): string | null {
  if (key.startsWith("page:")) return key;
  const c = CONTROLS.get(key);
  return c ? `page:${c.on}` : null;
}

// ── the DOM: groups, members, values ───────────────────────────────────

const PICKS = '[role=radio],[role=option],[role=menuitem],[role=menuitemradio],[role=menuitemcheckbox],input[type=radio]';

/** The members of a group target (its own selector, the marked ones, or a pick's options). */
export function membersOf(container: HTMLElement, key: string, wait: GuideWait): HTMLElement[] {
  const own = container.getAttribute("data-okuro-members");
  let list = [...container.querySelectorAll<HTMLElement>(own ?? `[data-okuro-member="${key}"]`)];
  if (!list.length && wait === "choose") list = [...container.querySelectorAll<HTMLElement>(PICKS)];
  return list.filter((el) => shown(el));
}

function memberOf(container: HTMLElement, key: string, wait: GuideWait, el: Element): HTMLElement | null {
  const members = membersOf(container, key, wait);
  return members.find((m) => m === el || m.contains(el)) ?? null;
}

const firstLine = (s: string) => words(s.split("\n").find((l) => l.trim()) ?? "");

/** What the user picked or used: the member's own value, the label it
 *  registered, its name, its first line of words. */
export function valueOf(el: Element): { value: string | null; detail: string | null } {
  const h = el as HTMLElement;
  const own = h.getAttribute("data-okuro-value") ?? targetLabel(h) ?? h.getAttribute("aria-label")
    ?? firstLine(h.innerText ?? h.textContent ?? "");
  return { value: own ? clip(words(own), 72) : null, detail: words(h.getAttribute("data-okuro-detail")) || null };
}

const FIELD = 'input:not([type=hidden]):not([type=checkbox]):not([type=radio]),textarea,[contenteditable=""],[contenteditable=true]';

/** Words that mark a field as a secret, wherever the page names it (its
 *  name, id, label, placeholder, autofill hint). */
const SECRET_FIELD = /pass(word|wd|phrase)?\b|secret|token|api[-_ ]?key|credential|unlock code|one-time-code|\bpin\b/i;

/**
 * A field okuro must never read: a password, anything inside
 * `[data-okuro-private]`, or a field the page names like a secret. What the
 * user types reaches the model (the view packet, the guide's report), so a
 * token pasted into a plain text field is refused here — the class, not just
 * `type=password`: the model can write its own steps onto any control.
 */
export function privateField(f: HTMLElement): boolean {
  if (f instanceof HTMLInputElement && f.type === "password") return true;
  if (f.closest("[data-okuro-private]")) return true;
  const labels = f instanceof HTMLInputElement || f instanceof HTMLTextAreaElement
    ? Array.from(f.labels ?? []).map((l) => l.textContent ?? "") : [];
  const names = [f.getAttribute("autocomplete"), f.getAttribute("name"), f.id,
    f.getAttribute("aria-label"), f.getAttribute("placeholder"), ...labels];
  return SECRET_FIELD.test(names.filter(Boolean).join(" "));
}

/** What was typed in a field (or a field inside `el`) — never a secret (privateField). */
export function fieldValue(el: Element): string | null {
  const f = (el.matches(FIELD) ? el : el.querySelector(FIELD) ?? el) as HTMLElement;
  if (privateField(f)) return null;
  const raw = f instanceof HTMLInputElement || f instanceof HTMLTextAreaElement ? f.value : f.innerText ?? f.textContent ?? "";
  const line = firstLine(raw.replace(/^#+\s*/, ""));
  return line ? clip(line, 72) : null;
}

/** The checked member of a pick (a default the user did not change). */
function checkedOf(container: HTMLElement, key: string): HTMLElement | null {
  const members = membersOf(container, key, "choose");
  const on = members.find((m) => m.getAttribute("aria-checked") === "true" || (m as HTMLInputElement).checked);
  if (on) return on;
  const combo = container.querySelector<HTMLElement>("[role=combobox], select");
  return combo ?? null;
}

/** A plain name for what the user clicked, for the off-plan answer. */
export function nameOfClick(el: Element): string {
  const c = (el.closest("button,a,[role=button],[role=tab],[role=menuitem],[role=option],[role=radio],input,select,textarea,summary,label,h1,h2,h3,h4,li,tr") ?? el) as HTMLElement;
  const n = c.getAttribute("aria-label") ?? c.getAttribute("title") ?? (c as HTMLInputElement).placeholder
    ?? firstLine(c.innerText ?? c.textContent ?? "");
  return clip(words(n), 40) || "that";
}

/** Covered by a sticky header, a floating toolbar: scroll it to the middle. */
function clearOfCovers(el: HTMLElement): void {
  if (typeof document.elementsFromPoint !== "function" || onCanvas(el)) return;
  const r = el.getBoundingClientRect();
  if (!r.width || !r.height) return;
  const hits = document.elementsFromPoint(r.left + r.width / 2, r.top + r.height / 2)
    .filter((h) => !h.closest("[data-okuro-layer]"));
  const top = hits[0];
  if (!top || top === el || el.contains(top) || top.contains(el)) return;
  el.scrollIntoView({ block: "center", inline: "nearest" });
}

// ── the store ──────────────────────────────────────────────────────────

interface Run {
  plan: GuidePlan;
  phase: "going" | "overview" | "step" | "away" | "done" | "stuck";
  index: number;
  results: GuideResult[];
  values: (string | null)[];
  /** The overview stop showing, and when it ends (set once okuro landed). */
  ov: number;
  ovPlacedAt: number;
  ovUntil: number | null;
  ovStart: number | null;
  /** The current step began (or began waiting) at. */
  since: number;
  /** The current step's control has been on screen. */
  seen: boolean;
  /** The page the guide works on (where the current step was last seen). */
  page: string | null;
  /** Steps okuro opened a page for (once each). */
  navigated: Set<number>;
  /** choose / input before its confirm: what the user picked or typed. */
  picked: { value: string | null; detail: string | null } | null;
  /** The last step's ack, said on the next card. */
  ack: string | null;
  lead: { text: string; until: number } | null;
  /** The last off-plan click (a step that vanished after it goes back). */
  offAt: number | null;
  /** When the step before this one completed (BACK_AFTER_PREV_MS). */
  doneAt: number;
  placed: string | null;
  idle: ReturnType<typeof setTimeout> | null;
  endAt: number | null;
  /** The going phase opened its page already. */
  opened: boolean;
}

const listeners = new Set<() => void>();
let snap: GuideSnapshot = { plan: null, status: null, index: 0, results: [], card: null, rev: 0 };
let run: Run | null = null;
let ticker: ReturnType<typeof setInterval> | null = null;
/** How okuro hears back once (the panel: POST /input origin "guide"). */
let reporter: ((note: string) => void) | null = null;
const now = () => Date.now();
const here = () => routeKey(window.location.pathname + window.location.search);

function emit(): void {
  if (!run) {
    snap = { plan: null, status: null, index: 0, results: [], card: null, rev: snap.rev + 1 };
  } else {
    snap = {
      plan: run.plan,
      status: run.phase === "done" ? "done" : run.phase === "stuck" ? "stuck" : run.phase === "away" ? "away" : "running",
      index: run.index,
      results: [...run.results],
      card: cardOf(run),
      rev: snap.rev + 1,
    };
  }
  for (const l of listeners) l();
}

function cardOf(r: Run): GuideCardView {
  const n = r.plan.steps.length;
  const step = r.plan.steps[Math.min(r.index, n - 1)]!;
  const lead = r.lead && r.lead.until > now() ? r.lead.text : null;
  if (r.phase === "going") {
    const waited = now() - r.since;
    return {
      mode: "going", top: r.plan.title, dots: null, ack: null, lead: null,
      doing: `Going to ${nameOfTarget(pageOfTarget(step.target) ?? step.target)}`,
      why: waited > LOADING_SAY_MS ? "Still loading — the page can take a while." : null,
      buttons: ["stop"], tone: null, at: r.placed,
    };
  }
  if (r.phase === "overview") {
    const stops = r.plan.overview;
    const o = stops[r.ov]!;
    return {
      mode: "overview", top: `This page · ${r.ov + 1} of ${stops.length}`, dots: { count: stops.length, at: r.ov },
      ack: null, lead: null, doing: o.say, why: null, buttons: ["skip", "stop"], tone: null, at: r.placed,
    };
  }
  if (r.phase === "away") {
    return {
      mode: "away", top: `Step ${r.index + 1} of ${n}`, dots: { count: n, at: r.index }, ack: null,
      lead: `You left ${nameOfTarget(pageOfTarget(step.target) ?? "page:")}.`,
      doing: "Continue takes you back to it.", why: step.do, buttons: ["continue", "stop"], tone: "warn", at: r.placed,
    };
  }
  if (r.phase === "done") {
    return {
      mode: "done", top: "Done", dots: { count: n, at: n, all: true }, ack: doneText(r.plan, r.values), lead: null,
      doing: "", why: null, buttons: ["close"], tone: "ok", at: r.placed,
    };
  }
  if (r.phase === "stuck") {
    return {
      mode: "stuck", top: `Step ${r.index + 1} of ${n}`, dots: { count: n, at: r.index }, ack: null,
      lead: `I can't find ${nameOfTarget(step.target)} here.`, doing: "I'm telling okuro — it answers in the chat.",
      why: step.do, buttons: ["close"], tone: "warn", at: r.placed,
    };
  }
  // a step
  const present = !!find(step.target);
  // An optional step the page has not shown is not announced: it is skipped
  // in a moment when a later one shows (no flash of a question that is not there).
  const unsure = step.optional && !present && !r.seen;
  const picked = r.picked && step.submit ? r.picked : null;
  const loading = !present && r.seen === false && now() - r.since > LOADING_SAY_MS;
  const buttons: GuideButton[] = [];
  if (r.index > 0) buttons.push("back");
  buttons.push(step.wait === "none" ? "next" : "skip", "stop");
  return {
    mode: "step",
    top: `Step ${r.index + 1} of ${n}`,
    dots: { count: n, at: r.index },
    ack: picked ? fillAck(step.ack ?? "{value}", picked.value, picked.detail) : r.ack,
    lead,
    doing: lead ? `${nameOfTarget(step.target)} is here.` : picked ? `Now press ${nameOfTarget(step.submit!)}` : unsure ? "…" : step.do,
    why: lead ? step.do : loading ? "Still loading — I'll wait for it." : unsure ? null : step.why ?? null,
    buttons,
    tone: lead ? "warn" : null,
    at: r.placed,
  };
}

/** Where `key` is on screen right now (a canvas node counts once in sight). */
function find(key: string): HTMLElement | null {
  const el = locate(key, "show");
  if (!el) return null;
  return el;
}

/** Where the blob sits for the step showing: a group's member, the confirm
 *  control once something was picked or typed, else the target itself. */
function aimFor(key: string): HTMLElement | null {
  const r = run;
  if (!r || r.placed !== key) return null;
  const el = find(key);
  if (!el || r.phase !== "step") return el;
  const step = r.plan.steps[r.index];
  if (!step || step.target !== key) return el;
  const members = step.wait === "click" || step.wait === "choose" ? membersOf(el, key, step.wait) : [];
  if (!members.length) return el;
  if (el.getAttribute("data-okuro-point") === "last") return members[members.length - 1]!;
  return members.find((m) => inSight(m) && m.getBoundingClientRect().top >= 0) ?? members[0]!;
}

function place(key: string | null, caption: string | null = null): void {
  if (!run) return;
  if (key && run.placed !== key) {
    const el = aimFor(key) ?? find(key);
    if (el) {
      clearOfCovers(el);
      if (onCanvas(el) && !inSight(el)) void bringIntoSight(el);
    }
  }
  if (run.placed !== key) {
    run.placed = key;
    copresence.guidePlace(key, caption);
    // the card hangs off where okuro is NOW (it keeps that control free)
    emit();
  }
}

function report(status: "done" | "stopped" | "stuck", extra?: string): void {
  if (!run) return;
  const note = reportNote(run.plan, status, run.index, run.results, extra);
  try {
    reporter?.(note);
  } catch {
    // a report that cannot be sent costs the user nothing on the page
  }
}

function end(): void {
  if (ticker) clearInterval(ticker);
  ticker = null;
  if (run?.idle) clearTimeout(run.idle);
  detach();
  run = null;
  copresence.guideRelease();
  emit();
}

/** A step is done: say what okuro understood, keep it, go on. */
function complete(value: string | null, detail: string | null): void {
  const r = run;
  if (!r || r.phase !== "step") return;
  const step = r.plan.steps[r.index]!;
  if (r.idle) clearTimeout(r.idle);
  r.idle = null;
  const ack = step.wait === "none" ? null : fillAck(step.ack ?? "{value}", value, detail);
  r.results[r.index] = { n: r.index + 1, got: ack };
  r.values[r.index] = value;
  r.ack = ack;
  next(r);
}

function skip(r: Run): void {
  // An optional step the page showed and the user went past ("open the flow
  // you want": they opened one) is done; one it never showed was skipped.
  r.results[r.index] = r.seen && r.plan.steps[r.index]!.optional ? { n: r.index + 1, got: null } : { n: r.index + 1, got: null, skipped: true };
  r.values[r.index] = null;
  r.ack = null;
  next(r);
}

function next(r: Run): void {
  r.index += 1;
  r.picked = null;
  r.lead = null;
  r.offAt = null;
  r.seen = false;
  r.since = now();
  r.doneAt = now();
  if (r.index >= r.plan.steps.length) {
    r.index = r.plan.steps.length - 1;
    r.phase = "done";
    r.endAt = now() + DONE_SHOW_MS;
    report("done");
  }
  emit();
}

function back(r: Run, to: number, lead: string | null): void {
  r.index = Math.max(0, to);
  r.results = r.results.slice(0, r.index);
  r.values = r.values.slice(0, r.index);
  r.picked = null;
  r.offAt = null;
  r.ack = null;
  r.seen = false;
  r.since = now();
  r.doneAt = now();
  r.lead = lead ? { text: lead, until: now() + LEAD_MS } : null;
  emit();
}

// ── one tick: where are we, what does the page show ────────────────────

function tick(): void {
  const r = run;
  if (!r) return;
  const co = copresence.get();
  if (!co.enabled || !co.open || !co.guide) {
    // The panel closed or okuro went off the page: the guide ends with it.
    report("stopped", "The chat panel closed.");
    end();
    return;
  }
  const t = now();
  if (r.phase === "done" || r.phase === "stuck") {
    if (r.endAt !== null && t >= r.endAt) end();
    return;
  }
  if (r.phase === "going") return going(r, t);
  if (r.phase === "overview") return overview(r, t);
  if (r.phase === "away") {
    const step = r.plan.steps[r.index]!;
    const passed = step.optional && laterShown(r);
    if ((r.page && here() === r.page) || find(step.target) || passed) {
      r.phase = "step";
      r.since = t - (passed ? SKIP_GRACE_MS + 1 : 0);
      emit();
      if (passed) skip(r);
    }
    return;
  }
  stepTick(r, t);
}

function going(r: Run, t: number): void {
  const first = r.plan.steps[0]!;
  // A guide on an open item (a flow) starts once that item is open here.
  const opened = !r.plan.open || !!find(r.plan.open);
  const anchor = !opened ? null
    : r.plan.overview.find((o) => find(o.target))?.target ?? (find(first.target) ? first.target : null);
  if (anchor) {
    r.page = here();
    r.phase = r.plan.overview.some((o) => find(o.target)) ? "overview" : "step";
    r.since = t;
    r.ovStart = null;
    if (r.phase === "overview") r.ov = r.plan.overview.findIndex((o) => find(o.target));
    emit();
    return r.phase === "overview" ? overview(r, t) : stepTick(r, t);
  }
  if (!r.opened) {
    r.opened = true;
    const route = r.plan.open ? routeFor(r.plan.open) : (routeFor(first.target) ?? r.plan.overview.map((o) => routeFor(o.target)).find(Boolean) ?? null);
    if (route && routeKey(route) !== here()) copresence.navigate(route);
  }
  // Waiting for the page: okuro at its title as soon as that shows.
  const title = pageOfTarget(r.plan.overview[0]?.target ?? first.target);
  if (title && find(title)) place(title, "this page is loading…");
  if (t - r.since > LOAD_MAX_MS) return stuck(r, `The page never showed it (waited ${Math.round(LOAD_MAX_MS / 1000)} s on ${here()}).`);
  emit();
}

function overview(r: Run, t: number): void {
  const stops = r.plan.overview;
  const o = stops[r.ov];
  if (!o) return startSteps(r, t);
  if (!find(o.target)) {
    r.ov += 1;
    r.ovUntil = null;
    return overview(r, t);
  }
  if (r.placed !== o.target) {
    place(o.target, "this page, in 3 s");
    r.ovPlacedAt = t;
    if (r.ovStart === null) r.ovStart = t;
    const left = stops.length - r.ov;
    const budget = OVERVIEW_BUDGET_MS - (t - r.ovStart);
    r.ovUntil = t + Math.max(OVERVIEW_MIN_MS, Math.min(OVERVIEW_MAX_MS, budget / left));
    emit();
    return;
  }
  if (r.ovUntil === null) return;
  if (t < r.ovUntil) return;
  r.ov += 1;
  r.ovUntil = null;
  if (r.ov >= stops.length) return startSteps(r, t);
  emit();
}

function startSteps(r: Run, t: number): void {
  r.phase = "step";
  r.since = t;
  r.doneAt = t;
  emit();
  // okuro goes to the step's control in the same tick its words show (the
  // card never hangs one tick off the overview's last part).
  stepTick(r, t);
}

function laterShown(r: Run): boolean {
  return r.plan.steps.slice(r.index + 1).some((s) => find(s.target));
}

function stepTick(r: Run, t: number): void {
  const step = r.plan.steps[r.index]!;
  const el = find(step.target);
  if (r.lead && r.lead.until <= t) {
    r.lead = null;
    emit();
  }
  // Optional, and a later step already shows: not needed here (a one-version
  // model has no quality question; an inspector already open needs no opening).
  if (step.optional && t - r.since > SKIP_GRACE_MS && laterShown(r)) return skip(r);
  if (el) {
    if (!r.seen) {
      r.seen = true;
      emit();
    }
    r.page = here();
    // Something picked or typed: okuro (and its scan) move to what confirms it.
    const confirm = r.picked && (r.picked.value || step.wait === "choose") && step.submit && find(step.submit) ? step.submit : null;
    place(confirm ?? step.target, `step ${r.index + 1} of ${r.plan.steps.length}`);
    return;
  }
  // Not on screen. A step that lives on another page is opened (below); on
  // the guide's own page, the user has left it: the guide waits for them.
  const route = routeFor(step.target);
  const planned = !!route && routeKey(route) !== r.page;
  if (!planned && r.page && here() !== r.page) {
    r.phase = "away";
    place(null, "the guide waits — Continue brings you back");
    emit();
    return;
  }
  // Gone after an off-plan action (Cancel, Back): the step the page shows.
  if (r.offAt !== null && t - r.offAt > BACK_AFTER_OFF_MS) {
    const j = earlierShown(r);
    r.offAt = null;
    if (j !== null) return back(r, j, `Back to step ${j + 1}.`);
  }
  // The previous step is still there and this one never came (a wrong password).
  if (r.index > 0 && !r.seen && t - r.doneAt > BACK_AFTER_PREV_MS && find(r.plan.steps[r.index - 1]!.target)
      && r.plan.steps[r.index - 1]!.wait !== "none" && !laterShown(r)) {
    return back(r, r.index - 1, "That didn't go through — once more.");
  }
  // On another page: open it (once per step).
  if (route && routeKey(route) !== here() && !r.navigated.has(r.index)) {
    r.navigated.add(r.index);
    copresence.navigate(route);
  }
  const title = pageOfTarget(step.target);
  if (title && find(title)) place(title, "waiting for the page…");
  if (t - r.since > LOAD_MAX_MS) {
    return stuck(r, `${nameOfTarget(step.target)} (${step.target}) never showed on ${here()} — waited ${Math.round(LOAD_MAX_MS / 1000)} s.`);
  }
  // The card's "still loading…" line appears on its own (cardOf reads the clock).
  if (t - r.since > LOADING_SAY_MS && t - r.since < LOADING_SAY_MS + TICK_MS * 2) emit();
}

function earlierShown(r: Run): number | null {
  for (let j = r.index - 1; j >= 0; j--) if (find(r.plan.steps[j]!.target)) return j;
  return null;
}

function stuck(r: Run, why: string): void {
  r.phase = "stuck";
  r.endAt = now() + STUCK_SHOW_MS;
  report("stuck", why);
  emit();
}

// ── the user's input (document listeners while a guide runs) ───────────

const ours = (el: Element) => !!el.closest("[data-okuro-layer], .chat-panel, [data-testid=chat-panel]");

function onClick(e: MouseEvent): void {
  const r = run;
  const el = e.target instanceof Element ? e.target : null;
  if (!r || !el || ours(el)) return;
  if (r.phase === "overview") {
    // A click ends the overview — and counts if it is step 1's input.
    startSteps(r, now());
  }
  if (r.phase !== "step") return;
  const step = r.plan.steps[r.index]!;
  const target = find(step.target);
  const submit = step.submit ? find(step.submit) : null;
  if (submit && (submit === el || submit.contains(el))) {
    if (step.wait === "choose" && target) {
      const v = r.picked ?? (() => {
        const c = checkedOf(target, step.target);
        return c ? valueOf(c) : { value: null, detail: null };
      })();
      return complete(v.value, v.detail);
    }
    if (step.wait === "input" && target) return complete(fieldValue(target), null);
    return complete(null, null);
  }
  if (target && (target === el || target.contains(el))) {
    if (step.wait === "click") {
      const members = membersOf(target, step.target, "click");
      if (members.length) {
        const m = memberOf(target, step.target, "click", el);
        if (!m) return offPlan(r, el);
        const v = valueOf(m);
        return complete(v.value, v.detail);
      }
      const v = valueOf(target);
      return complete(v.value, v.detail);
    }
    if (step.wait === "choose") {
      const m = memberOf(target, step.target, "choose", el);
      if (!m) return; // inside the pick, not on an option: nothing to say
      const v = valueOf(m);
      if (!step.submit) return complete(v.value, v.detail);
      r.picked = v;
      emit();
      return;
    }
    return; // input / submit / none: the click itself is not the answer
  }
  // A step to read ("open the flow you want", "each service has Restart"):
  // whatever the user clicks may be what it says — never answered as wrong.
  if (step.wait === "none") return;
  offPlan(r, el);
}

function offPlan(r: Run, el: Element): void {
  r.lead = { text: `That's “${nameOfClick(el)}”.`, until: now() + LEAD_MS };
  r.offAt = now();
  emit();
}

function onInput(e: Event): void {
  const r = run;
  const el = e.target instanceof Element ? e.target : null;
  if (!r || !el || r.phase !== "step" || ours(el)) return;
  const step = r.plan.steps[r.index]!;
  if (step.wait !== "input") return;
  const target = find(step.target);
  if (!target || !(target === el || target.contains(el))) return;
  const value = fieldValue(target);
  r.picked = { value, detail: null };
  if (r.idle) clearTimeout(r.idle);
  r.idle = null;
  if (!step.submit && value) {
    r.idle = setTimeout(() => {
      if (run === r && r.phase === "step" && r.plan.steps[r.index] === step) complete(fieldValue(target) ?? value, null);
    }, INPUT_IDLE_MS);
  }
  emit();
}

function onSubmit(e: Event): void {
  const r = run;
  const form = e.target instanceof HTMLFormElement ? e.target : null;
  if (!r || !form || r.phase !== "step" || ours(form)) return;
  const step = r.plan.steps[r.index]!;
  const target = find(step.target);
  if (!target || !(form === target || form.contains(target) || target.contains(form))) return;
  if (step.wait === "submit") return complete(fieldValue(form), null);
  if (step.wait === "input" && !step.submit) return complete(fieldValue(target), null);
}

function onKey(e: KeyboardEvent): void {
  const r = run;
  const el = e.target instanceof Element ? e.target : null;
  if (!r) return;
  // Esc ends the guide wherever the focus is — the chat composer too (it
  // still has it after the question; measured: an Esc there was ignored) —
  // unless it closes a menu the focused field owns (the slash menu).
  if (e.key === "Escape") {
    if (el?.getAttribute("aria-expanded") === "true") return;
    guide.stop();
    return;
  }
  if (el && ours(el)) return;
  if (e.key !== "Enter" || r.phase !== "step" || !el) return;
  const step = r.plan.steps[r.index]!;
  const target = find(step.target);
  if (step.wait === "input" && !step.submit && target && (target === el || target.contains(el)) && el instanceof HTMLInputElement) {
    const v = fieldValue(target);
    if (v) complete(v, null);
  }
}

let attached = false;
function attach(): void {
  if (attached) return;
  attached = true;
  document.addEventListener("click", onClick, true);
  document.addEventListener("input", onInput, true);
  document.addEventListener("submit", onSubmit, true);
  document.addEventListener("keydown", onKey, true);
}
function detach(): void {
  if (!attached) return;
  attached = false;
  document.removeEventListener("click", onClick, true);
  document.removeEventListener("input", onInput, true);
  document.removeEventListener("submit", onSubmit, true);
  document.removeEventListener("keydown", onKey, true);
}

// ── the API ────────────────────────────────────────────────────────────

/** A target a step may name: a control, a page, an item (copresence's kinds). */
const KEY = new RegExp(`^(?:ui|page|${CO_KINDS.join("|")}):[A-Za-z0-9][A-Za-z0-9_.-]{0,255}$`);

/** A plan as the event carries it, checked like the server checked it. */
export function planOf(raw: unknown): GuidePlan | null {
  if (!raw || typeof raw !== "object") return null;
  const p = raw as Record<string, unknown>;
  const steps = Array.isArray(p.steps) ? p.steps.slice(0, GUIDE_MAX_STEPS) : [];
  const ok = steps
    .filter((s): s is Record<string, unknown> => !!s && typeof s === "object")
    .map((s) => ({
      do: words(String(s.do ?? "")),
      target: String(s.target ?? ""),
      wait: (GUIDE_WAITS as readonly string[]).includes(String(s.wait)) ? (s.wait as GuideWait) : "none",
      ...(typeof s.ack === "string" ? { ack: s.ack } : {}),
      ...(typeof s.why === "string" ? { why: s.why } : {}),
      ...(typeof s.submit === "string" ? { submit: s.submit } : {}),
      ...(s.optional === true ? { optional: true } : {}),
    }))
    .filter((s) => s.do && KEY.test(s.target) && (!s.submit || KEY.test(s.submit)));
  if (!ok.length) return null;
  const overview = (Array.isArray(p.overview) ? p.overview : [])
    .filter((o): o is Record<string, unknown> => !!o && typeof o === "object")
    .map((o) => ({ target: String(o.target ?? ""), say: words(String(o.say ?? "")) }))
    .filter((o) => o.say && KEY.test(o.target))
    .slice(0, 5);
  return {
    id: String(p.id ?? "g"),
    title: words(String(p.title ?? "")) || ok[0]!.do,
    ...(typeof p.howto === "string" ? { howto: p.howto } : {}),
    ...(typeof p.open === "string" ? { open: p.open } : {}),
    overview,
    steps: ok,
    ...(typeof p.done === "string" ? { done: p.done } : {}),
  };
}

export const guide = {
  subscribe(l: () => void): () => void {
    listeners.add(l);
    return () => listeners.delete(l);
  },
  get(): GuideSnapshot {
    return snap;
  },
  /** A plan arrived (copresence hands over ui_guide): a running guide gives way. */
  start(plan: GuidePlan): void {
    if (run) end();
    run = {
      plan, phase: "going", index: 0, results: [], values: [], ov: 0, ovPlacedAt: 0, ovUntil: null,
      ovStart: null, since: now(), seen: false, page: null, navigated: new Set(), picked: null, ack: null,
      lead: null, offAt: null, doneAt: now(), placed: null, idle: null, endAt: null, opened: false,
    };
    copresence.guideTake();
    attach();
    emit();
    tick();
    ticker = setInterval(tick, TICK_MS);
  },
  /** The card's buttons. */
  press(button: GuideButton): void {
    const r = run;
    if (!r) return;
    if (button === "stop") return guide.stop();
    if (button === "close") return end();
    if (button === "continue" && r.phase === "away") {
      const route = routeFor(r.plan.steps[r.index]!.target) ?? r.page;
      if (route) copresence.navigate(route);
      r.since = now();
      return;
    }
    if (r.phase === "overview" && button === "skip") return startSteps(r, now());
    if (r.phase !== "step") return;
    if (button === "back" && r.index > 0) return back(r, r.index - 1, null);
    if (button === "skip") return skip(r);
    if (button === "next" && r.plan.steps[r.index]!.wait === "none") return complete(null, null);
  },
  /** Esc / Stop: the guide ends now; okuro hears where the user stopped. */
  stop(): void {
    const r = run;
    if (!r) return;
    if (r.phase !== "done" && r.phase !== "stuck") report("stopped");
    end();
  },
  /** The panel says how okuro hears back (null: no session). */
  setReporter(fn: ((note: string) => void) | null): void {
    reporter = fn;
  },
  /** Tests only. */
  _reset(): void {
    if (ticker) clearInterval(ticker);
    ticker = null;
    detach();
    run = null;
    reporter = null;
    snap = { plan: null, status: null, index: 0, results: [], card: null, rev: 0 };
  },
  /** Tests only: one tick now. */
  _tick(): void {
    tick();
  },
};

/** The guide, live (the layer's card, the panel's packet). */
export function useGuide(): GuideSnapshot {
  return useSyncExternalStore(guide.subscribe, guide.get);
}

/** The view packet's `guide` (web/view_context.py GuideDetail), or null. */
export function guidePacket(s: GuideSnapshot = snap): Record<string, unknown> | null {
  if (!s.plan || !s.status) return null;
  return {
    id: s.plan.id,
    title: clip(s.plan.title, 80),
    status: s.status,
    step: Math.min(s.index, s.plan.steps.length),
    of: s.plan.steps.length,
    results: s.results.filter(Boolean).map((r) => ({ n: r.n, ...(r.got ? { got: clip(r.got, 80) } : {}), ...(r.skipped ? { skipped: true } : {}) })),
  };
}

// copresence hands ui_guide events over; the blob aims where the guide says.
copresence.onGuide((event: CoStreamEvent) => {
  const plan = planOf((event as unknown as { guide?: unknown }).guide);
  if (plan) guide.start(plan);
}, aimFor);
