// SPDX-License-Identifier: Apache-2.0
/**
 * okuro's MANUAL OF ITS OWN APP, as the page reads it — where a `ui:` control
 * or a `page:` lives, so `ui_point` can open it from anywhere (copresence.ts
 * REACH, step 3) and land.
 *
 * ONE FILE, TWO READERS. The data is `src/okuro/web/ui_manual.json`, in the
 * Python package (the wheel ships it; it excludes this frontend tree). The MCP
 * server reads it for `ui_manual(query)` — the pages, controls and how-tos with
 * their route and the target that goes there — and checks `ui_point` targets
 * against it. The page reads it here. `shell/tests/ui-manual.test.ts` fails when
 * a leaf, a section or a registered `ui:` control has no entry, or an entry
 * names one that no longer exists: the manual cannot drift from the shell.
 *
 * TARGETS:
 *   ui:<page>.<control>        a control a page registers (useCopresenceTarget)
 *   page:<topic>.<leaf>        a page — okuro lands on its title (PageTitle.tsx)
 *   page:<topic>.<leaf>.<sec>  one section of it (`?view=<sec>`)
 * A control that lives only on an open item (a task's Stop) has no route: okuro
 * cannot open "a task" without its id, so it points only where one is open.
 */
// NAMED imports, so the bundle carries the pages and controls only: the
// how-tos (most of the file) are the MCP tool's, and Rollup drops what no
// one imports (measured: none of their text is in the built chunks).
import { controls, pages, topics, v } from "../../../../ui_manual.json";

export interface ManualSection {
  id: string;
  title: string;
  route: string;
  purpose?: string;
  words?: string[];
}

export interface ManualPage {
  id: string;
  title: string;
  /** null for a surface that is not a page (the chat panel beside every page). */
  route: string | null;
  purpose: string;
  where?: string;
  words?: string[];
  /** The item kinds the page shows (CO_KINDS). */
  kinds?: string[];
  sections: ManualSection[];
}

export interface ManualControl {
  id: string;
  label: string;
  /** The page or section it is on (`know.notes`, `deliver.produce.abilities`). */
  on: string;
  does: string;
  /** Shown only while an item of this kind is open (a task's Stop). */
  needs?: string;
  /** Shown only after this control was used (a Try's licence question). */
  after?: string;
  /** A GROUP the guide reads a member of: "model" (which row's Try), "choice"
   *  (which option), "node" (which node) — shell/chat/guide.ts. */
  group?: string;
  words?: string[];
}

/** One step of a how-to: ONE target, what the user does there and what the
 *  guide waits for (shell/chat/guide.ts GuideStep). */
export interface ManualStep {
  do: string;
  target: string;
  wait: "click" | "choose" | "input" | "submit" | "none";
  ack?: string;
  why?: string;
  submit?: string;
  optional?: boolean;
  /** A status read-out: the step only shows the person something to read, so
   *  it may target a `page:` (shell/tests/co-gate/howtos.ts, rule 2). */
  read?: boolean;
}

export interface ManualHowto {
  id: string;
  task: string;
  on: string;
  point?: string;
  steps: ManualStep[];
  overview?: { target: string; say: string }[];
  done?: string;
  words?: string[];
}

/** What the page reads of the manual — everything but the how-tos. */
export interface Manual {
  v: number;
  topics: Record<string, string>;
  pages: ManualPage[];
  controls: ManualControl[];
}

export const MANUAL: Manual = { v, topics, pages: pages as ManualPage[], controls: controls as ManualControl[] };

/** page or section id → its route (null: not a page). */
const ROUTES = new Map<string, string | null>();
for (const p of MANUAL.pages) {
  ROUTES.set(p.id, p.route);
  for (const s of p.sections) ROUTES.set(`${p.id}.${s.id}`, s.route ?? p.route);
}
const CONTROLS = new Map(MANUAL.controls.map((c) => [c.id, c]));

/** The route that shows `key` (a `ui:` control or a `page:`), or null when
 *  okuro cannot open it from here (unknown, the panel, or needs an open item). */
export function manualRoute(key: string): string | null {
  if (key.startsWith("page:")) return ROUTES.get(key.slice(5)) ?? null;
  const c = CONTROLS.get(key);
  if (!c || c.needs) return null;
  return ROUTES.get(c.on) ?? null;
}

/** A control the manual files on a surface that is not a page (`on: "panel"`,
 *  route null): chrome beside every page — the chat, the corner, the sidebar,
 *  the topic bar, read aloud — never one page's own. */
export function manualIsChrome(key: string): boolean {
  const c = CONTROLS.get(key);
  return !!c && ROUTES.has(c.on) && ROUTES.get(c.on) === null;
}

/** The page a control lives on, as a target — where okuro lands when it
 *  opened that page and the control is not showing (an empty list renders
 *  none). Null when the control has no page okuro can open. */
export function manualPageOf(key: string): string | null {
  return key.startsWith("ui:") && manualRoute(key) ? `page:${CONTROLS.get(key)!.on}` : null;
}

/** The targets a page's title answers to: the leaf, and — on a leaf's own
 *  list (no detail open) — the section on show. */
export function pageKeys(topic: string, leaf: string, section?: string | null): string[] {
  const keys = [`page:${topic}.${leaf}`];
  if (section) keys.push(`page:${topic}.${leaf}.${section}`);
  return keys;
}
