// SPDX-License-Identifier: Apache-2.0
/**
 * CO-PRESENCE — THE TOOL TABLE. Which okuro tool sends okuro's blob to which
 * kind of thing on a page, read from the chat's stream events. Pure: no store,
 * no DOM. One entry per tool (`CO_TOOLS`); a page joins by registering its
 * rows as `<kind>:<id>` (shell/chat/copresence.ts `useCopresenceTarget`).
 *
 * Split out of copresence.ts (2026-11-05) so the table and the pages can grow
 * without touching the store and the flight logic.
 */
import { bareToolName, resultField, TARGET_ROUTES } from "./action-router";
import { personPath } from "@/components/people-ng/person/model";

/** `work` is home only: a turn in flight between words (copresence.ts THE TURN). */
export type CoState = "idle" | "listen" | "answer" | "work" | "read" | "write" | "ask" | "show";
export type CoMark = "seen" | "read" | "new" | "ask";

export interface CoStep {
  key: string;
  state: CoState;
  mark?: CoMark | null;
  /** The call an "ask" waits on — its resolution ends the ask. */
  call?: string;
  label?: string;
  /** A show inside the item's editor: the words to point at (shell/chat/quote.ts). */
  quote?: string;
  /** The item's own title, as the server read it (said, never shown). */
  title?: string;
  /** One stop of a ui_point TOUR (`stops`): which of how many. A stop that is
   *  not the last is shown STOP_MS, the last waits for a click (copresence.ts). */
  stop?: { index: number; count: number };
  /** A step that unfolds: once okuro has reached it, the steps this returns
   *  come next (the parts of a page's item, shell/chat/parts.ts). */
  then?: () => CoStep[];
}

/** The slice of a stream event co-presence reads. */
export interface CoEvent {
  type: string;
  seq?: number;
  call_id?: string;
  tool_name?: string;
  args?: Record<string, unknown>;
  outcome?: string;
  result?: unknown;
  /** tool_call_done: the ids of a result cut at the event's size (mcp/_registry.py). */
  result_ids?: readonly string[];
  /** tool_call_start: the call's tier (read / write / …) — the watch follows reads only. */
  tier?: string;
  target?: string;
  label?: string;
  /** ui_point: words inside the target note to point at, and its title. */
  quote?: string;
  title?: string;
  /** ui_point: several things to show IN ORDER (a tour), each with its words. */
  stops?: readonly { target?: unknown; label?: unknown }[];
}

/** A walk visits at most this many hits (a list, a search, a watched result). */
export const MAX_SEEN = 6;
/** The outcomes of a call that went through. */
export const OK_OUTCOMES: ReadonlySet<string> = new Set(["auto", "approved", "edited", "done", "ok"]);

// ── the table ─────────────────────────────────────────────────────────

/** The kinds of thing okuro can go to on a page (`<kind>:<id>`). Mirrored in
 *  the server's `ui_point` target check (bridge/mcp_tools.py `_UI_POINT_KINDS`). */
export const CO_KINDS = ["note", "flow", "task", "person", "todo", "file", "corpus", "node", "section"] as const;
export type CoKind = (typeof CO_KINDS)[number];

/**
 * A NODE ON A GRAPH CANVAS: `node:<view>.<doc>.<node>` — the canvas's store,
 * its document's id, the node's id. Every flow and workflow id and every node
 * id in the store is `[A-Za-z0-9_-]` (measured 2026-11-07: 109 flows, 1,481
 * nodes, 9 workflows, 43 nodes), so the dots split it without escaping.
 *
 *   flow      a flow_designer document — the /flow editor AND the tasks gantt
 *             (`?flow=<id>`) draw it, so one key reaches the node in either
 *   workflow  an orchestrator workflow (/work/workflows/<id>)
 *
 * Mirrored in bridge/mcp_tools.py `_UI_NODE_VIEWS` / `_UI_NODE_TARGET`.
 */
export const NODE_VIEWS = ["flow", "workflow"] as const;
export type NodeView = (typeof NODE_VIEWS)[number];

/** The key of node `node` of document `doc` on a `view` canvas. */
export function nodeKey(view: NodeView, doc: string, node: string): string {
  return `node:${view}.${doc}.${node}`;
}

/** `<view>.<doc>.<node>` (a node key without `node:`) → its parts, or null. */
export function nodeParts(id: string): { view: NodeView; doc: string; node: string } | null {
  const m = /^(flow|workflow)\.([A-Za-z0-9][A-Za-z0-9_-]{0,127})\.([A-Za-z0-9][A-Za-z0-9_-]{0,127})$/.exec(id);
  return m ? { view: m[1] as NodeView, doc: m[2]!, node: m[3]! } : null;
}

/**
 * A SECTION OF A REPORT IN THE /flow READER: `section:<artifact id>.<heading
 * slug>` — the artifact a flow links and one of its headings
 * (flow_designer/links.py slug rule). The reader registers every heading it
 * shows under this key and reveals one (switches tab, scrolls) on request.
 * Mirrored in bridge/mcp_tools.py `_ui_target` (the section must exist).
 */
export function sectionKey(artifact: string, slug: string): string {
  return `section:${artifact}.${slug}`;
}

/** `<artifact id>.<slug>` (a section key without `section:`) → its parts. */
export function sectionParts(id: string): { artifact: string; slug: string } | null {
  const m = /^([0-9a-f-]{36})\.([a-z0-9-]+)$/.exec(id);
  return m ? { artifact: m[1]!, slug: m[2]! } : null;
}

const enc = encodeURIComponent;

/**
 * Where each kind lives: the route okuro opens to reach `<kind>:<id>` that is
 * not on screen. EVERY kind has one (the type says so). Each is the page's own
 * address, read from its URL handling — not a guess:
 *
 *   note    `/know/notes?note=<id>`            notes.tsx opens that note
 *   flow    `/work/flow/<id>`                  the editor (`new` → ?view=new)
 *   task    `/work/tasks/<id>`                 mounts/work-tasks.tsx → task-detail
 *   person  `/deliver/people/<id>`             PEOPLE's person page — the one
 *                                              address, `personPath` (ruling B);
 *                                              the shell files it under DIRECTORY
 *   file    `/know/corpora/<id>?view=files`    files-api `fileDetailPath`
 *   corpus  `/know/corpora`                    the list; it shows every corpus
 *   todo    `/start/inbox?view=board`          NO page opens one todo — the
 *           board shows every project's open work (six cards a lane), so a
 *           todo past its lane's six is not on it and the blob parks home.
 *   node    `/work/flow/<doc>` | `/work/workflows/<doc>`   the editor that
 *           draws the node's document (`nodeParts`); its canvas pans to it
 *   section `/work/flow`                        a report section is shown by the
 *           /flow reader that links it (it reveals the section); no address
 *           opens one alone, so with no reader open okuro offers the flows
 */
export const CO_ROUTES: Readonly<Record<CoKind, (id: string) => string>> = {
  // a section lives in a flow's reader and NO address names a report alone:
  // the reader showing it reveals it (useCopresenceRevealer "section"); with
  // no reader open okuro can only offer the flows
  section: () => "/work/flow",
  note: (id) => TARGET_ROUTES.note!(id),
  flow: (id) => TARGET_ROUTES.flow!(id),
  task: (id) => `/work/tasks/${enc(id)}`,
  person: (id) => personPath(id),
  file: (id) => `/know/corpora/${enc(id)}?view=files`,
  corpus: () => "/know/corpora",
  todo: () => "/start/inbox?view=board",
  // the canvas that draws its document (a malformed key is refused before)
  node: (id) => {
    const p = nodeParts(id);
    if (!p) return "/work/flow";
    return p.view === "workflow" ? `/work/workflows/${enc(p.doc)}` : TARGET_ROUTES.flow!(p.doc);
  },
};

/** Where a rule reads the id(s) from. */
export type CoIdFrom =
  /** One of the call's arguments (a start rule, or a done rule's call args). */
  | { arg: string }
  /** One string in the JSON result, e.g. `["note", "id"]`. */
  | { path: readonly string[] }
  /** Each `id` of a JSON list in the result, e.g. `["results"]` (`[]` = the
   *  result IS the list) — up to six. `key` reads another field of each row
   *  (a file search hit's `id` is its unit; `file_id` is the file). */
  | { list: readonly string[]; key?: string }
  /** Each capture of a pattern in a TEXT result (tools that answer in
   *  markdown, not JSON) — up to six. The pattern must carry the `g` flag. */
  | { text: RegExp };

export interface CoRule {
  /** `start` = the call's start (its arguments); `done` = its result, OK only. */
  on: "start" | "done";
  kind: CoKind;
  id: CoIdFrom;
  state: Extract<CoState, "read" | "write" | "ask">;
  mark?: CoMark;
  /** The rule holds only when the call did NOT pass this argument — a save
   *  without an id is a create, and only a create is "new". */
  unlessArg?: string;
  /** The rule holds only when this top-level field of the JSON result is not
   *  true — an ingest of bytes already stored answers `existed: true`. */
  unlessResult?: string;
}

const read = (kind: CoKind, id: CoIdFrom): CoRule => ({ on: "start", kind, id, state: "read", mark: "read" });
const seen = (kind: CoKind, id: CoIdFrom): CoRule => ({ on: "done", kind, id, state: "read", mark: "seen" });
const write = (kind: CoKind, id: CoIdFrom): CoRule => ({ on: "start", kind, id, state: "write" });
const ask = (kind: CoKind, id: CoIdFrom): CoRule => ({ on: "start", kind, id, state: "ask", mark: "ask" });
const created = (kind: CoKind, id: CoIdFrom, unless?: { arg?: string; result?: string }): CoRule => ({
  on: "done", kind, id, state: "write", mark: "new",
  ...(unless?.arg ? { unlessArg: unless.arg } : {}),
  ...(unless?.result ? { unlessResult: unless.result } : {}),
});

/**
 * ONE ENTRY PER TOOL. The result shapes are the tools' own (read from their
 * handlers, not guessed): notes + flow + orchestrator answer JSON, the people
 * tools answer markdown — hence the `text` sources. "ask" is for the tools a
 * chat always asks about (destructive tier, CHAT_ASK_TOOLS in tool_tiers.py).
 */
export const CO_TOOLS: Readonly<Record<string, readonly CoRule[]>> = {
  // notes — okuro/sense/mcp_tools.py note_* (JSON)
  note_get: [read("note", { arg: "id" })],
  note_backlinks: [read("note", { arg: "id" })],
  note_update: [write("note", { arg: "id" })],
  note_delete: [ask("note", { arg: "id" })],
  note_search: [seen("note", { list: ["results"] })],
  note_list: [seen("note", { list: ["notes"] })],
  note_create: [created("note", { path: ["note", "id"] })],

  // flow — okuro/flow_designer/mcp_tools.py (JSON)
  flow_designer_get: [read("flow", { arg: "id" })],
  flow_designer_history: [read("flow", { arg: "id" })],
  flow_designer_list: [seen("flow", { list: ["flows"] })],
  flow_designer_save: [write("flow", { arg: "id" }), created("flow", { path: ["flow", "id"] }, { arg: "id" })],
  flow_designer_restore: [write("flow", { arg: "id" })],
  flow_designer_delete: [ask("flow", { arg: "id" })],

  // tasks (orchestrator runs) — okuro/sense/mcp_tools.py orchestrator_* (JSON)
  orchestrator_status: [read("task", { arg: "task_id" })],
  // per-task views name the task; view=tasks lists them under data.tasks
  orchestrator_inspect: [read("task", { arg: "task_id" }), seen("task", { list: ["data", "tasks"] })],
  orchestrator_create: [created("task", { path: ["task_id"] })],
  orchestrator_continue: [write("task", { arg: "task_id" })],
  orchestrator_approve: [ask("task", { arg: "task_id" })],
  list_task_events: [read("task", { arg: "task_id" })],

  // people — okuro/peer/persons.py (markdown)
  person_get: [read("person", { arg: "person_id" })],
  person_lens: [read("person", { arg: "person_id" })],
  person_translate: [read("person", { arg: "person_id" })],
  person_update: [write("person", { arg: "person_id" })],
  person_update_sliders: [write("person", { arg: "person_id" })],
  person_merge: [write("person", { arg: "keep_id" }), write("person", { arg: "merge_id" })],
  // "Person added: **Ada** (`ada`)" — anchored, so a refusal naming a taken id is not "new"
  person_add: [created("person", { text: /^Person added: .*\(`([a-z0-9][a-z0-9-]*)`\)/gm })],
  // "| ada | Ada | … |" table rows; the "| ID |" header is upper case
  person_list: [seen("person", { text: /^\| ([a-z0-9][a-z0-9-]*) \|/gm })],
  // "| 1 | Ada (`ada`) | … |"
  person_match: [seen("person", { text: /\(`([a-z0-9][a-z0-9-]*)`\)/g })],

  // todos — okuro/sense/todos.py via sense/mcp_tools.py (JSON). todo_list
  // answers a bare array of rows; todo_add / todo_update / todo_get one row.
  // todo_add of an ACTIVE duplicate answers the existing row with no flag
  // that says so (`_find_active_duplicate`), so that row is marked new too.
  todo_get: [read("todo", { arg: "todo_id" })],
  todo_update: [write("todo", { arg: "todo_id" })],
  todo_done: [write("todo", { arg: "todo_id" })],
  todo_list: [seen("todo", { list: [] })],
  todo_add: [created("todo", { path: ["id"] })],

  // files — okuro/files/mcp_tools.py (JSON; a refusal is {"error"} with no id)
  file_read: [read("file", { arg: "file_id" })],
  file_claims_list: [read("file", { arg: "file_id" })],
  file_versions: [read("file", { arg: "file_id" })],
  file_diff: [read("file", { arg: "file_id" })],
  // file_id = search INSIDE that file; else a bare array of hits whose `id`
  // is the UNIT and `file_id` the file
  file_search: [read("file", { arg: "file_id" }), seen("file", { list: [], key: "file_id" })],
  file_list: [seen("file", { list: [] })],
  // same bytes + same project answers the stored row with existed: true
  file_ingest: [created("file", { path: ["id"] }, { result: "existed" })],
  file_rename: [write("file", { arg: "file_id" })],
  file_rebuild: [write("file", { arg: "file_id" })],
  file_link_version: [write("file", { arg: "file_id" }), write("file", { arg: "supersedes" })],
  file_delete: [ask("file", { arg: "file_id" })],

  // corpora — okuro/corpus/lifecycle.py via sense/mcp_tools.py (JSON; id =
  // "<workspace>__<name>")
  corpus_list: [seen("corpus", { list: ["corpora"] })],
  corpus_add: [created("corpus", { path: ["id"] })],
  corpus_sync: [write("corpus", { arg: "corpus_id" })],
  corpus_remove: [ask("corpus", { arg: "corpus_id" })],
};

/** What `ui_point` may target: a control, a page (its title — okuro's
 *  manual, shell/chat/manual.ts), any kind in the table, or a canvas node
 *  (`node:<view>.<doc>.<node>`, its own grammar). */
const TARGET = new RegExp(
  `^(?:(?:ui|page|${CO_KINDS.filter((k) => k !== "node").join("|")}):[A-Za-z0-9][A-Za-z0-9_.-]{0,127}` +
    `|node:(?:${NODE_VIEWS.join("|")})\\.[A-Za-z0-9][A-Za-z0-9_-]{0,127}\\.[A-Za-z0-9][A-Za-z0-9_-]{0,127})$`,
);

/** A ui_point TOUR shows at most this many stops — mirrored in the server's
 *  check (bridge/mcp_tools.py `_UI_POINT_MAX_STOPS`). */
export const MAX_STOPS = 6;

/** The kinds whose editor okuro can point at words in (`ui_point` quote) —
 *  mirrored in the server's check (bridge/mcp_tools.py `_ui_point`). */
export const QUOTE_KINDS: readonly CoKind[] = ["note"];

/** Ids of a list result (`{results:[{id}]}`, `{data:{tasks:[{id}]}}`), in order. */
export function resultIds(result: unknown, ...path: string[]): string[] {
  return listIds(result, path, "id");
}

/** Each row's `key` of the list at `path` (`[]` = the result is the list),
 *  in order, without repeats, at most six. */
function listIds(result: unknown, path: readonly string[], key: string): string[] {
  let value: unknown = result;
  if (typeof result === "string") {
    try {
      value = JSON.parse(result);
    } catch {
      // A long result is cut at the event's size cap: read the ids textually.
      const re = new RegExp(`"${key}"\\s*:\\s*"([^"]+)"`, "g");
      return [...new Set([...result.matchAll(re)].map((m) => m[1]!))].slice(0, MAX_SEEN);
    }
  }
  for (const k of path) value = value && typeof value === "object" ? (value as Record<string, unknown>)[k] : null;
  if (!Array.isArray(value)) return [];
  const ids = value
    .map((r) => (r && typeof r === "object" ? (r as Record<string, unknown>)[key] : null))
    .filter((id): id is string => typeof id === "string" && !!id);
  return [...new Set(ids)].slice(0, MAX_SEEN);
}

/** A top-level field of a JSON result (an object), or undefined. */
function resultFlag(result: unknown, field: string): unknown {
  let value: unknown = result;
  if (typeof result === "string") {
    try {
      value = JSON.parse(result);
    } catch {
      // cut at the size cap: the flag is a literal near the top
      return new RegExp(`"${field}"\\s*:\\s*true\\b`).test(result) || undefined;
    }
  }
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)[field]
    : undefined;
}

/** The id(s) one rule reads from one event. */
function idsOf(from: CoIdFrom, event: CoEvent): string[] {
  if ("arg" in from) {
    const v = event.args?.[from.arg];
    return typeof v === "string" && v ? [v] : [];
  }
  if ("path" in from) {
    const id = resultField(event.result, ...from.path);
    return id ? [id] : [];
  }
  if ("list" in from) return listIds(event.result, from.list, from.key ?? "id");
  if (typeof event.result !== "string") return [];
  return [...new Set([...event.result.matchAll(from.text)].map((m) => m[1]!))].slice(0, MAX_SEEN);
}

/** One stream event → where the blob goes on the page. Pure. A done event
 *  carries its call's arguments when the caller kept them (`unlessArg`). */
export function stepsFor(event: CoEvent): CoStep[] {
  if (event.type === "ui_point" && Array.isArray(event.stops) && event.stops.length) {
    // A TOUR: the things to show, in order, each with its words. A stop the
    // page could not name is dropped; the rest keep their order.
    const stops = event.stops
      .slice(0, MAX_STOPS)
      .map((s) => ({ key: String(s?.target ?? "").trim(), label: typeof s?.label === "string" ? s.label.trim() : "" }))
      .filter((s) => TARGET.test(s.key));
    return stops.map((s, index) => ({
      key: s.key,
      state: "show",
      ...(s.label ? { label: s.label } : {}),
      stop: { index, count: stops.length },
    }));
  }
  if (event.type === "ui_point") {
    const target = String(event.target ?? "");
    if (!TARGET.test(target)) return [];
    const step: CoStep = { key: target, state: "show", label: event.label || undefined };
    // Words to point at, inside the item's editor — for a kind that has one.
    const quote = typeof event.quote === "string" ? event.quote.trim() : "";
    if (quote && (QUOTE_KINDS as readonly string[]).includes(target.slice(0, target.indexOf(":")))) {
      step.quote = quote;
      if (typeof event.title === "string" && event.title.trim()) step.title = event.title.trim();
    }
    return [step];
  }
  const on = event.type === "tool_call_start" ? "start" : event.type === "tool_call_done" ? "done" : null;
  if (!on) return [];
  if (on === "done" && !OK_OUTCOMES.has(String(event.outcome ?? ""))) return [];
  const steps: CoStep[] = [];
  for (const rule of CO_TOOLS[bareToolName(event.tool_name)] ?? []) {
    if (rule.on !== on) continue;
    if (rule.unlessArg && event.args?.[rule.unlessArg]) continue;
    if (rule.unlessResult && resultFlag(event.result, rule.unlessResult) === true) continue;
    for (const id of idsOf(rule.id, event)) {
      steps.push({
        key: `${rule.kind}:${id}`,
        state: rule.state,
        ...(rule.mark ? { mark: rule.mark } : {}),
        ...(rule.state === "ask" ? { call: event.call_id } : {}),
      });
    }
  }
  return steps;
}

