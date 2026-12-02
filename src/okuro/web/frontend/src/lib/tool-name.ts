// SPDX-License-Identifier: Apache-2.0
/**
 * ONE SPELLING FOR A TOOL, WHICHEVER ASSISTANT CALLED IT.
 *
 * The chat panel's stream comes from four providers, and each names okuro's
 * tools its own way on the events that are not okuro's own (measured on the
 * panel, 2026-11-05):
 *
 *   claude   argument fragments + its own cards  `mcp__okuro__note_create`
 *   local    argument fragments of a long-tail    `okuro_tool_call`
 *            call                                 {name: "note_create", arguments: {…}}
 *   codex    —  (its okuro calls are announced by okuro, by bare name)
 *   agy      —  (the same; agy reports no tool events of its own)
 *
 * okuro's own announcement (the gate's start / done / approval) always says
 * `note_create`. Co-presence, the calm footnotes and the action router read
 * names through here, so all of them see that one spelling.
 *
 * Only OKURO's prefix is stripped: an outside server's tool that happens to
 * share a name with an okuro tool is not okuro's, and must not move the page.
 */
import { isSettled, parsePartialJson } from "./partial-json";

/** The local loop's meta tool for every okuro tool outside its short list. */
export const META_CALL = "okuro_tool_call";

/** okuro announces its own tools by bare name; claude names them mcp__okuro__x. */
export function bareToolName(name: string | undefined | null): string {
  return String(name ?? "").replace(/^mcp__okuro__/, "");
}

/**
 * The okuro tool a call really is — read through the local loop's
 * `okuro_tool_call` wrapper when the call is one. `args` are the call's
 * arguments when whole; `argsText` the JSON written so far (a call still
 * being drafted), read only once its `name` is whole.
 */
export function innerToolName(
  name: string | undefined | null,
  args?: Record<string, unknown> | null,
  argsText?: string,
): string {
  const bare = bareToolName(name);
  if (bare !== META_CALL) return bare;
  if (typeof args?.name === "string" && args.name) return bareToolName(args.name);
  if (argsText) {
    const parsed = parsePartialJson(argsText);
    const inner = (parsed.value as Record<string, unknown> | undefined)?.name;
    if (typeof inner === "string" && inner && isSettled(parsed, "name")) return bareToolName(inner);
  }
  return bare;
}
