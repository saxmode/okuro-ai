// SPDX-License-Identifier: Apache-2.0
/**
 * SLASH COMMANDS IN THE CHAT PANEL'S INPUT — owner ruling D3 (2026-10-13).
 *
 * A message that starts with `/` is a command to the PANEL, never text for the
 * model. An unknown one answers with the help line and is not sent: a typo
 * like `/modle` must not cost a turn.
 *
 * ONE REGISTRY (`SLASH_COMMANDS`) — owner ruling 2026-10-14: typing `/` shows
 * every command with a one-line description. The parser, the help line and
 * the menu all read this list, so the menu can never offer a command the
 * parser does not run, or miss one it does. A new command is one entry here
 * (name, usage, summary, parse) plus its case in the panel's `runSlash`.
 *
 * `//text` sends the literal `/text` — the one escape, for a message that
 * really starts with a slash.
 */

import type { ComposerSuggestion } from "@/components/inline/composer-menu";

export type SlashCommand =
  | { kind: "none"; text: string }
  | { kind: "mcp-reconnect" }
  | { kind: "model"; name: string }
  | { kind: "new" }
  | { kind: "context" }
  | { kind: "tools"; section: string | null }
  | { kind: "help"; reason: string };

/** Which second-level list a command's argument draws from (the host fills it). */
export type SlashArgSource = "model" | "tools-section";

export interface SlashCommandSpec {
  /** The word after `/`, lower case. */
  name: string;
  /** How it is typed, arguments included — shown in the menu and the help. */
  usage: string;
  /** One line: what it does. */
  summary: string;
  /** What the menu inserts on completion (defaults to `/name`). */
  insert?: string;
  /** The argument's second-level list, when the host can offer one. */
  args?: SlashArgSource;
  /** The words after the name, already split, lower-cased where it matters. */
  parse(args: string[]): SlashCommand;
}

export const SLASH_COMMANDS: readonly SlashCommandSpec[] = [
  {
    name: "mcp",
    usage: "/mcp reconnect okuro",
    summary: "Fresh agent process and okuro tool connection, same conversation",
    insert: "/mcp reconnect okuro",
    parse(args) {
      const [verb, server] = args.map((a) => a.toLowerCase());
      if (verb === "reconnect" && (server === undefined || server === "okuro")) {
        return { kind: "mcp-reconnect" };
      }
      return { kind: "help", reason: "Only `/mcp reconnect okuro` is supported." };
    },
  },
  {
    name: "model",
    usage: "/model <name>",
    summary: "Switch model (same provider re-attaches; another starts a new session)",
    args: "model",
    parse(args) {
      const name = args.join(" ").trim();
      if (!name) return { kind: "help", reason: "Usage: /model <name>, e.g. /model sonnet" };
      return { kind: "model", name };
    },
  },
  {
    name: "new",
    usage: "/new",
    summary: "End this session; the next message starts a fresh one",
    parse: () => ({ kind: "new" }),
  },
  {
    name: "context",
    usage: "/context",
    summary: "Show the page context the next message carries",
    parse: () => ({ kind: "context" }),
  },
  {
    name: "tools",
    usage: "/tools [all|<section>]",
    summary: "Show this session's tools; all widens, a section re-scopes",
    args: "tools-section",
    parse(args) {
      const section = args.join(" ").trim().toLowerCase();
      return { kind: "tools", section: section || null };
    },
  },
];

export const SLASH_HELP = `Commands: ${SLASH_COMMANDS.map((c) => c.usage).join(" · ")}  (start with // to send a literal /)`;

export function findSlashCommand(name: string): SlashCommandSpec | undefined {
  const n = name.toLowerCase();
  return SLASH_COMMANDS.find((c) => c.name === n);
}

export function parseSlash(raw: string): SlashCommand {
  const text = raw.trim();
  if (!text.startsWith("/")) return { kind: "none", text: raw };
  if (text.startsWith("//")) return { kind: "none", text: text.slice(1) };

  const [head, ...rest] = text.slice(1).split(/\s+/);
  const cmd = (head ?? "").toLowerCase();
  const spec = findSlashCommand(cmd);
  if (!spec) return { kind: "help", reason: `Unknown command /${cmd}.` };
  return spec.parse(rest.filter(Boolean));
}

// ── the menu's model (pure — the component only renders it) ───────────

/** One row of the menu — the composer's own suggestion shape. */
export type SlashMenuItem = ComposerSuggestion;

/** One value of a second-level list (a model, a tool section). */
export interface SlashArgOption {
  value: string;
  label?: string;
  hint?: string;
  disabled?: boolean;
}

export type SlashArgOptions = Partial<Record<SlashArgSource, readonly SlashArgOption[]>>;

/**
 * What the menu shows for the composer's text, or `null` when it is closed.
 *
 * Open only while the text is ONE line that starts with a single `/`:
 *   `/`, `/mo`        → the commands whose name starts with what was typed
 *                       (then those that merely contain it);
 *   `/model so`       → that command's argument list, filtered.
 * A command with no argument list closes the menu once a space follows it.
 */
export function slashMenu(
  text: string,
  argOptions: SlashArgOptions = {},
  commands: readonly SlashCommandSpec[] = SLASH_COMMANDS,
): SlashMenuItem[] | null {
  if (!text.startsWith("/") || text.startsWith("//") || text.includes("\n")) return null;
  const body = text.slice(1);
  const space = body.search(/\s/);
  if (space < 0) {
    const typed = body.toLowerCase();
    const starts = commands.filter((c) => c.name.startsWith(typed));
    const contains = commands.filter((c) => !c.name.startsWith(typed) && c.name.includes(typed));
    return [...starts, ...contains].map((c) => ({
      key: c.name,
      label: c.usage,
      hint: c.summary,
      completion: c.insert ?? (c.args || c.usage.includes(" ") ? `/${c.name} ` : `/${c.name}`),
    }));
  }
  const spec = findSlashCommand(body.slice(0, space));
  if (!spec?.args) return null;
  const options = argOptions[spec.args] ?? [];
  const typed = body.slice(space).trim().toLowerCase();
  return options
    .filter(
      (o) =>
        !typed ||
        o.value.toLowerCase().includes(typed) ||
        (o.label ?? "").toLowerCase().includes(typed),
    )
    .map((o) => ({
      key: `${spec.name}:${o.value}`,
      label: o.label ?? o.value,
      hint: o.hint ?? (o.label && o.label !== o.value ? o.value : ""),
      completion: `/${spec.name} ${o.value}`,
      disabled: o.disabled,
    }));
}
