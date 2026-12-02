// SPDX-License-Identifier: Apache-2.0
/**
 * THE ACTION ROUTER — act in context, as a class (owner ruling 4, 2026-10-13).
 *
 * When the user asks the chat to do something in okuro, the chat (a) moves the
 * UI to that context, (b) does it with okuro tools, (c) the user SEES it
 * happen. This module is (a) and the wiring for (c). It is driven by the
 * session's own event stream — the `tool_call_start` / `tool_call_done` events
 * every chat surface already receives over SSE, plus `ui_stream` (content as
 * it is written; server `okuro/web/ui_stream.py`).
 *
 *   ui_stream begin note:new        → navigate to Notes; the page shows a live draft
 *   ui_stream append …              → the draft grows (live-stream.ts)
 *   note_create done {note.id}      → the draft is SAVED; navigate to that note
 *   ui_stream begin flow:new        → navigate to a blank Flow canvas
 *   ui_stream append {node}/{edge}  → nodes and edges appear as they are written
 *   flow_designer_save done         → SAVED; the canvas loads the stored flow
 *
 * ARGUMENTS AS THEY ARE WRITTEN (owner ruling 2026-10-14, option A). The
 * model's own save call streams its arguments (`tool_input_delta`, live
 * only). For a tool with a `live` spec the router reads the growing JSON with
 * the tolerant reader (`lib/partial-json.ts`) and feeds the same live store:
 *
 *   note_create fragments            → Notes opens at once; the body grows
 *   flow_designer_save fragments     → a blank canvas; each node/edge appears
 *                                      as its JSON object closes
 *   the call's done                  → SAVED, exactly as above
 *
 * A fragment that arrives out of order (the panel joined mid-call) stops the
 * draft; the stored record still opens on done. Fragments are keyed by the
 * CLIENT's call id; okuro's start names it `provider_call_id`.
 *
 * A THIRD CASE IS DATA. One `TARGET_ROUTES` entry (where the kind lives), one
 * `ACTION_MAP` entry per persisting tool, a `useLiveStream(kind)` renderer on
 * the page, and the kind in the server's `ACT_TARGETS`. Nothing here branches
 * on a kind.
 *
 * ARMED BY A SEND, NOT BY TIME — the same rule as auto-read in
 * `InlineSessionView`: opening a stored conversation replays its whole stream,
 * and a replay must never drag the user across okuro. The panel arms the
 * router when the user sends; events are handled once each (by seq).
 */
import { isSettled, parsePartialJson, type JsonPath, type PartialJson } from "@/lib/partial-json";
import { createSeqGate } from "@/lib/seq-gate";
import { bareToolName, META_CALL } from "@/lib/tool-name";
import { applyUiStream, clearLiveStream, markSaved, type UiStreamOp } from "./live-stream";

// One spelling for every provider lives in lib/tool-name; co-presence imports
// it from here.
export { bareToolName };

type Args = Record<string, unknown>;

/** Where each act-target kind lives. `new` = a record not saved yet. */
export const TARGET_ROUTES: Record<string, (id: string) => string> = {
  // `?note=new` DRILLS TO THE EDITOR. With the panel open the Notes plane is
  // narrow enough to be master-detail, and bare `/know/notes` showed the list
  // only — the live draft streamed into a hidden pane (measured on the
  // harness 2026-10-14). "new" never replaces the open note (notes.tsx).
  note: (id) => `/know/notes?note=${encodeURIComponent(id)}`,
  flow: (id) => (id === "new" ? "/work/flow?view=new" : `/work/flow/${encodeURIComponent(id)}`),
};

export interface ActionEntry {
  /** The act-target kind this tool persists (live-stream key, route table). */
  kind: string;
  /** Where to go as the call STARTS (args known), or null to stay. */
  onStart?: (args: Args) => string | null;
  /** The stored record's id from the tool's result (and args). */
  savedId: (result: unknown, args: Args) => string | null;
  /** react-query keys to refetch once it is stored. */
  invalidate?: readonly (readonly unknown[])[];
  /** Render the call's arguments WHILE they are written (tool_input_delta). */
  live?: LiveSpec;
}

/** What a page draws of a tool's arguments while they are being written. */
export interface LiveSpec {
  /** The target id (`new` for a record not saved yet); null = not known yet. */
  target(args: Args, settled: (...path: JsonPath) => boolean): string | null;
  /** The growing text (a note's markdown). */
  text?(args: Args): string | undefined;
  /** The JSON lines so far, in a stable order — only COMPLETE items. */
  lines?(args: Args, settled: (...path: JsonPath) => boolean): Record<string, unknown>[];
}

const str = (v: unknown): string | undefined => (typeof v === "string" ? v : undefined);
const arr = (v: unknown): Record<string, unknown>[] =>
  Array.isArray(v) ? (v.filter((x) => x && typeof x === "object") as Record<string, unknown>[]) : [];

const NOTE_LIVE: LiveSpec = {
  target: (a, settled) => (str(a.id) !== undefined ? (settled("id") ? str(a.id)! : null) : "new"),
  text: (a) => str(a.body),
};

const NOTE_UPDATE_LIVE: LiveSpec = {
  // An update draws over the note it updates — once its id is whole.
  target: (a, settled) => (settled("id") ? (str(a.id) ?? null) : null),
  text: (a) => str(a.body),
};

const FLOW_LIVE: LiveSpec = {
  target: (a, settled) => {
    if (str(a.id) !== undefined) return settled("id") ? str(a.id)! : null;
    return a.name !== undefined || a.nodes !== undefined ? "new" : null;
  },
  // The same lines a ui_stream draw sends: meta once the name is whole, then
  // each node, then each edge — the reader keeps half an object out.
  lines: (a, settled) => {
    const out: Record<string, unknown>[] = [];
    if (settled("name") || a.nodes !== undefined) {
      out.push({
        type: "meta",
        name: str(a.name) ?? "",
        ...(settled("description") ? { description: str(a.description) } : {}),
      });
    }
    for (const node of arr(a.nodes)) out.push({ type: "node", node });
    for (const edge of arr(a.edges)) out.push({ type: "edge", edge });
    return out;
  },
};

/** Dig `path` out of a tool result, which arrives as a JSON string. */
export function resultField(result: unknown, ...path: string[]): string | null {
  let value: unknown = result;
  if (typeof result === "string") {
    try {
      value = JSON.parse(result);
    } catch {
      // The event carries at most 16,000 chars of a result (mcp/_registry
      // _EVENT_RESULT_CHARS): a long note's body cuts the JSON. The id sits
      // near the top of the object, so read it textually from the head.
      const [first, last] = [path[0], path[path.length - 1]];
      const from = first ? result.indexOf(`"${first}"`) : 0;
      if (from < 0 || !last) return null;
      const m = new RegExp(`"${last}"\\s*:\\s*"([^"]+)"`).exec(result.slice(from));
      return m?.[1] ?? null;
    }
  }
  for (const key of path) {
    if (!value || typeof value !== "object") return null;
    value = (value as Record<string, unknown>)[key];
  }
  return typeof value === "string" && value ? value : null;
}

export const ACTION_MAP: Record<string, ActionEntry> = {
  note_create: {
    kind: "note",
    savedId: (r) => resultField(r, "note", "id"),
    invalidate: [["notes"]],
    live: NOTE_LIVE,
  },
  note_update: {
    kind: "note",
    onStart: (a) => (typeof a.id === "string" && a.id ? TARGET_ROUTES.note!(a.id) : null),
    savedId: (r, a) => resultField(r, "note", "id") ?? (typeof a.id === "string" ? a.id : null),
    invalidate: [["notes"]],
    live: NOTE_UPDATE_LIVE,
  },
  flow_designer_save: {
    kind: "flow",
    savedId: (r, a) => resultField(r, "flow", "id") ?? (typeof a.id === "string" ? a.id : null),
    live: FLOW_LIVE,
  },
};

/** One call's arguments, read as they grow. */
interface Draft {
  text: string;
  gap: boolean;
  kind?: string;
  target?: string;
  shownText: number;
  shownLines: number;
}

/** The slice of an SSE event the router reads. */
export interface RouterEvent {
  type: string;
  seq?: number;
  call_id?: string;
  /** okuro's card: the client's id its argument fragments carried. */
  provider_call_id?: string;
  tool_name?: string;
  /** tool_input_delta: one fragment of the arguments and where it starts. */
  partial_json?: string;
  offset?: number;
  args?: Args;
  outcome?: string;
  result?: unknown;
  kind?: string;
  id?: string;
  op?: string;
  payload?: string;
  lines?: Record<string, unknown>[];
}

export interface ActionRouterDeps {
  navigate(to: string): void;
  /** The current `pathname + search`, to skip a no-op navigation. */
  here(): string;
  invalidate?(key: readonly unknown[]): void;
}

export interface ActionRouter {
  /** The user sent a message — act on what follows. */
  arm(): void;
  readonly armed: boolean;
  handle(event: RouterEvent): void;
}

const OK_OUTCOMES = new Set(["auto", "approved", "edited", "done", "ok"]);

export function createActionRouter(deps: ActionRouterDeps): ActionRouter {
  let armed = false;
  const seqs = createSeqGate();
  const starts = new Map<string, { tool: string; args: Args; draftKind?: string }>();
  const drafts = new Map<string, Draft>();

  const go = (to: string | null | undefined) => {
    if (to && to !== deps.here()) deps.navigate(to);
  };

  /** Fold one argument fragment into its draft and the page's live stream. */
  const onFragment = (event: RouterEvent) => {
    const id = event.call_id;
    if (!id) return;
    let draft = drafts.get(id);
    if (!draft) {
      draft = { text: "", gap: false, shownText: 0, shownLines: 0 };
      drafts.set(id, draft);
    }
    if (draft.gap) return;
    const offset = event.offset ?? 0;
    if (offset < draft.text.length) return; // already folded in
    if (offset > draft.text.length) {
      draft.gap = true; // joined mid-call: the stored record opens on done
      return;
    }
    draft.text += event.partial_json ?? "";

    let tool = bareToolName(event.tool_name);
    const parsed: PartialJson = parsePartialJson(draft.text);
    let args = (parsed.value && typeof parsed.value === "object" ? parsed.value : {}) as Args;
    let base: JsonPath = [];
    if (tool === META_CALL) {
      if (!isSettled(parsed, "name")) return;
      tool = String(args.name ?? "");
      args = (args.arguments && typeof args.arguments === "object" ? args.arguments : {}) as Args;
      base = ["arguments"];
    }
    const entry = ACTION_MAP[tool];
    const live = entry?.live;
    if (!entry || !live) return;
    const settled = (...path: JsonPath) => isSettled(parsed, ...base, ...path);

    if (draft.target === undefined) {
      const target = live.target(args, settled);
      if (target === null) return;
      draft.kind = entry.kind;
      draft.target = target;
      go(TARGET_ROUTES[entry.kind]?.(target));
      applyUiStream({ kind: entry.kind, id: target, op: "begin" });
    }
    const kind = draft.kind!;
    const target = draft.target;
    const text = live.text?.(args);
    if (text !== undefined && text.length > draft.shownText) {
      applyUiStream({ kind, id: target, op: "append", payload: text.slice(draft.shownText) });
      draft.shownText = text.length;
    }
    const lines = live.lines?.(args, settled) ?? [];
    if (lines.length > draft.shownLines) {
      applyUiStream({ kind, id: target, op: "append", lines: lines.slice(draft.shownLines) });
      draft.shownLines = lines.length;
    }
  };

  return {
    arm() {
      armed = true;
    },
    get armed() {
      return armed;
    },
    handle(event) {
      // New once, in any order (lib/seq-gate.ts: the server can send 27 before 26).
      if (typeof event.seq === "number" && !seqs.fresh(event.seq)) return;
      if (!armed) return;

      if (event.type === "tool_input_delta") {
        onFragment(event);
        return;
      }

      if (event.type === "ui_stream") {
        const kind = event.kind ?? "";
        const route = TARGET_ROUTES[kind];
        if (!route || !event.id || !event.op) return;
        if (event.op === "begin") go(route(event.id));
        applyUiStream({
          kind,
          id: event.id,
          op: event.op as UiStreamOp["op"],
          payload: event.payload,
          lines: event.lines,
        });
        return;
      }

      if (event.type === "tool_call_start" && event.call_id) {
        // The arguments are whole now: the draft (keyed by the client's id —
        // the same id for a CLI tool, provider_call_id on okuro's card) ends.
        const draftId = event.provider_call_id ?? event.call_id;
        const draft = drafts.get(draftId);
        drafts.delete(draftId);
        const tool = bareToolName(event.tool_name);
        const entry = ACTION_MAP[tool];
        if (!entry) return;
        const drawn = draft?.kind && draft.target !== undefined ? draft : undefined;
        starts.set(event.call_id, { tool, args: event.args ?? {}, draftKind: drawn?.kind });
        if (drawn) applyUiStream({ kind: drawn.kind!, id: drawn.target!, op: "end" });
        go(entry.onStart?.(event.args ?? {}));
        return;
      }

      if (event.type === "tool_call_done" && event.call_id) {
        const started = starts.get(event.call_id);
        starts.delete(event.call_id);
        const tool = started?.tool ?? bareToolName(event.tool_name);
        const entry = ACTION_MAP[tool];
        if (!entry) return;
        if (!OK_OUTCOMES.has(String(event.outcome ?? ""))) {
          // Nothing was stored: a draft drawn from the call's own arguments
          // must not linger as if it were.
          if (started?.draftKind) clearLiveStream(started.draftKind);
          return;
        }
        const savedId = entry.savedId(event.result, started?.args ?? {});
        if (!savedId) return;
        markSaved(entry.kind, savedId);
        for (const key of entry.invalidate ?? []) deps.invalidate?.(key);
        go(TARGET_ROUTES[entry.kind]?.(savedId));
      }
    },
  };
}
