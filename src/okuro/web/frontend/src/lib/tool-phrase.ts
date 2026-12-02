// SPDX-License-Identifier: Apache-2.0
/**
 * WHAT A PERSON WOULD SAY ABOUT A TOOL CALL — the calm chat's words (owner
 * pick 2026-11-05: option A, "the conversation is the center; the machine is
 * the periphery").
 *
 * GENERIC, NOT A TABLE PER TOOL. A tool name is `<noun>_<verb>` or
 * `<verb>_<noun>` (note_get, read_memory, flow_designer_save, person_list…):
 * the verb picks the phrase, the noun picks the object. A name neither half
 * recognises falls back to "used N tools" — a new tool is never mislabelled,
 * only unnamed. Protocol tools (bootstrap, tool search, progress logging) are
 * okuro's own housekeeping and never appear in the conversation at all.
 */
import type { ToolCard } from "@/types/inline";
import { innerToolName } from "./tool-name";

type Verb = "read" | "list" | "search" | "write" | "delete" | "run" | "edit" | "show" | "check" | "walk" | "look";

/** Housekeeping the person never needs to read about. Tool discovery is
 *  housekeeping under every provider's name for it: claude's `ToolSearch`,
 *  the local loop's `okuro_tool_search`. */
const PROTOCOL = new Set([
  "bootstrap", "bootstrap_project", "ToolSearch", "okuro_tool_search", "session_report",
  "log_progress", "ui_context", "ui_stream", "capture_thought", "write_memory",
]);

/** An assistant's OWN tools, by each provider's name for them: claude's
 *  Bash / Edit / Write / NotebookEdit, codex's `shell` (codex.py
 *  COMMAND_EXECUTION_TOOL_NAME). agy and the local loop report none. */
const NATIVE: Record<string, Verb> = {
  Bash: "run", shell: "run", Edit: "edit", Write: "edit", NotebookEdit: "edit",
};

/** noun prefix/suffix → [singular, plural]. Longest match wins. */
const NOUNS: [string, [string, string]][] = [
  ["flow_designer", ["flow", "flows"]],
  ["note_folder", ["folder", "folders"]],
  ["note", ["note", "notes"]],
  ["person", ["person", "people"]],
  ["todo", ["todo", "todos"]],
  ["orchestrator", ["task", "tasks"]],
  ["memory", ["memory", "memories"]],
  ["file", ["file", "files"]],
  ["cortex", ["code file", "code files"]],
  ["artifact", ["report", "reports"]],
  ["library", ["library", "libraries"]],
];

/** okuro's look at the machine (the System pages' read-only tools): what each
 *  one checks. "Checking your services…", never "Reading something…". */
const SYSINFO: Record<string, [string, string]> = {
  sysinfo_service_health: ["service", "services"],
  sysinfo_system_overview: ["machine", "machine"],
  sysinfo_gpu_status: ["GPU", "GPUs"],
  sysinfo_storage_status: ["disk", "disks"],
  sysinfo_disk_health: ["disk", "disks"],
  sysinfo_docker_status: ["container", "containers"],
  sysinfo_port_status: ["port", "ports"],
};

const VERBS: [RegExp, Verb][] = [
  [/(^|_)(search|find|match)(_|$)/, "search"],
  [/(^|_)(list|folders)(_|$)/, "list"],
  [/(^|_)(get|read|backlinks|versions|diff|claims|status|inspect|recall)(_|$)/, "read"],
  [/(^|_)(delete|remove)(_|$)/, "delete"],
  [/(^|_)(create|update|save|write|add|set|rename|move|ingest)(_|$)/, "write"],
];

/** The card's tool in okuro's one spelling (lib/tool-name), read through the
 *  local loop's wrapper — whole arguments, or the ones still being written. */
function nameOf(card: Pick<ToolCard, "tool_name" | "args" | "args_text">): string {
  return innerToolName(card.tool_name, card.args, card.args_text);
}

export function isProtocolTool(name: string): boolean {
  return PROTOCOL.has(innerToolName(name));
}

function nounOf(name: string): [string, string] | null {
  if (SYSINFO[name]) return SYSINFO[name]!;
  let best: [string, [string, string]] | null = null;
  for (const entry of NOUNS) {
    if (name.includes(entry[0]) && (!best || entry[0].length > best[0].length)) best = entry;
  }
  return best ? best[1] : null;
}

function verbOf(name: string): Verb | null {
  if (NATIVE[name]) return NATIVE[name]!;
  if (name === "ui_point") return "show";
  if (name === "ui_walk") return "walk";
  // a guide shows the user how, step by step, on the page (shell/chat/guide.ts)
  if (name === "ui_guide") return "show";
  // okuro's manual of its own app (where / how in okuro): a look-up, not research
  if (name === "ui_manual") return "look";
  if (name.startsWith("sysinfo_")) return "check";
  for (const [re, v] of VERBS) if (re.test(name)) return v;
  return null;
}

const PAST: Record<Verb, string> = {
  read: "read", list: "looked through", search: "searched", write: "wrote", delete: "deleted", run: "ran", edit: "edited", show: "showed you", check: "checked", walk: "walked you through", look: "looked up",
};
const NOW: Record<Verb, string> = {
  read: "Reading", list: "Looking through", search: "Searching", write: "Writing", delete: "Deleting", run: "Running", edit: "Editing", show: "Showing you", check: "Checking", walk: "Walking you through", look: "Looking up",
};

/** One run as a footnote: "Read 3 notes · wrote 1 note". Protocol calls drop out. */
export function runPhrase(cards: ToolCard[]): string {
  const groups = new Map<string, { verb: Verb; noun: [string, string] | null; n: number }>();
  let unnamed = 0;
  let declined = 0;
  for (const c of cards) {
    const name = nameOf(c);
    if (PROTOCOL.has(name)) continue;
    // The user's own "not now" is not something okuro did, nor a failure.
    if (c.state === "denied") {
      declined += 1;
      continue;
    }
    const verb = verbOf(name);
    if (!verb) {
      unnamed += 1;
      continue;
    }
    const noun = verb === "run" ? (["command", "commands"] as [string, string])
      : verb === "edit" ? (["file", "files"] as [string, string])
      : verb === "show" || verb === "walk" || verb === "look" ? null
      : nounOf(name);
    const key = `${verb}:${noun?.[0] ?? ""}`;
    const g = groups.get(key) ?? { verb, noun, n: 0 };
    g.n += 1;
    groups.set(key, g);
  }
  const parts = [...groups.values()].map(({ verb, noun, n }) => {
    if (verb === "show") return "showed you where";
    if (verb === "walk") return "walked you through the page";
    if (verb === "look") return "looked it up in okuro's manual";
    if (verb === "search") return noun ? `searched ${noun[1]}` : "searched";
    // A check looks at a whole set (all services, every GPU): no count of calls.
    if (verb === "check") return noun ? `checked ${noun[0] === "machine" ? "the machine" : `your ${noun[1]}`}` : "checked";
    if (verb === "list") return noun ? `looked through ${noun[1]}` : "looked through a list";
    if (!noun) return `${PAST[verb]} ${n === 1 ? "something" : `${n} things`}`;
    return `${PAST[verb]} ${n} ${n === 1 ? noun[0] : noun[1]}`;
  });
  if (unnamed) parts.push(`used ${unnamed} ${unnamed === 1 ? "tool" : "tools"}`);
  if (declined) parts.push(declined === 1 ? "you said not now" : `you said not now to ${declined}`);
  const text = parts.join(" · ");
  return text ? text[0]!.toUpperCase() + text.slice(1) : "";
}

/** What okuro is doing right now: "Reading your notes…". */
export function nowPhrase(card: ToolCard): string {
  const name = nameOf(card);
  if (PROTOCOL.has(name)) return "Getting ready…";
  const verb = verbOf(name);
  if (!verb) return "Working…";
  if (verb === "run") return "Running a command…";
  if (verb === "edit") return "Editing a file…";
  if (verb === "show") return "Showing you…";
  if (verb === "walk") return "Walking you through the page…";
  if (verb === "look") return "Looking it up in okuro's manual…";
  const noun = nounOf(name);
  return noun ? `${NOW[verb]} your ${noun[1]}…` : `${NOW[verb]}…`;
}

/** The consent question, one sentence: "Delete a note?", "Run `echo hello`?". */
export function askPhrase(card: ToolCard): string {
  const name = nameOf(card);
  const verb = verbOf(name);
  const a = card.args ?? {};
  const cmd = typeof a.command === "string" ? a.command : null;
  const path = typeof a.file_path === "string" ? a.file_path.split("/").pop() : null;
  const title = typeof a.title === "string" ? `“${a.title}”` : null;
  if (verb === "run") return cmd ? `Run \`${cmd.length > 60 ? cmd.slice(0, 57) + "…" : cmd}\` on this machine?` : "Run a command on this machine?";
  if (verb === "edit") return path ? `Change the file ${path}?` : "Change a file on this machine?";
  const noun = nounOf(name);
  const thing = title ?? (noun ? `a ${noun[0]}` : "something");
  if (verb === "delete") return `Delete ${thing}? It can't be restored.`;
  if (verb === "write") return `Save ${thing}?`;
  return `Allow okuro to ${name.replace(/_/g, " ")}?`;
}
