// <!-- AGENT_HEADER
// role: code
// purpose: The words and pure edits of PRODUCE · Lists (Prompt Sets P6): the
//   items as typed one per line (the library's own cleaning rule), the
//   partial PUT body, "used in N Prompts and M runs" (the counts GET /lists
//   and /uses carry) and what "Archive or delete" says: Delete for ANY list
//   (owner 2026-11-04 — nothing blocks it any more); the ask tells first how
//   many saved Prompts lose a set and that runs keep their own copy. What
//   "Recreate" (an AI list asked again) and "Undo recreate" say. No React —
//   the one list editor (components/produce/sets/list-editor.tsx) renders
//   them, on the Lists page, in the Make box's drawer and on a set chip.
// index: cleanLines | ListDraft | listChange | plural | usedIn | sentence | removeWords |
//   lostBy | recreateText | beforeLine
// AGENT_HEADER_END -->
import type { PromptListRecord } from "./make-api";

/** The items as typed, one per line: each stripped, blank lines dropped, a
 *  repeat kept once at its first place — the library's own rule (P2 D4). */
export function cleanLines(text: string): string[] {
  return [...new Set(text.split("\n").map((s) => s.trim()).filter(Boolean))];
}

const same = (a: readonly string[], b: readonly string[]) =>
  a.length === b.length && a.every((x, i) => x === b[i]);

export interface ListDraft {
  name: string;
  /** the items as typed, one per line */
  items: string;
  tags: string[];
}

/** The partial PUT body: only what differs from the stored list (P2 D5). */
export function listChange(
  list: Pick<PromptListRecord, "name" | "items" | "tags">,
  draft: ListDraft,
): { name?: string; items?: string[]; tags?: string[] } {
  const out: { name?: string; items?: string[]; tags?: string[] } = {};
  const name = draft.name.trim();
  if (name !== list.name) out.name = name;
  const items = cleanLines(draft.items);
  if (!same(items, list.items)) out.items = items;
  if (!same(draft.tags, list.tags)) out.tags = [...draft.tags];
  return out;
}

export const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

/** "used in 1 Prompt and 2 runs" · "not used in any Prompt or run". */
export function usedIn(prompts: number, runs: number): string {
  if (!prompts && !runs) return "not used in any Prompt or run";
  const parts = [prompts ? plural(prompts, "Prompt", "Prompts") : "", runs ? plural(runs, "run", "runs") : ""];
  return `used in ${parts.filter(Boolean).join(" and ")}`;
}

export const sentence = (s: string) => `${s.charAt(0).toUpperCase()}${s.slice(1)}.`;

/** What "Archive or delete" says, by whether the list is archived and how
 *  many saved Prompts and runs use it. Delete is always offered (owner
 *  2026-11-04); `loses` names the saved Prompts that lose a set, and the text
 *  says runs keep their own copy — said first, never a block. */
export function removeWords(
  archived: boolean,
  prompts: number,
  runs: number,
): { text: string; loses: string | null } {
  const readers = prompts && runs ? "those Prompts and runs" : runs ? "those runs" : "those Prompts";
  const keep = archived
    ? "Unarchive brings it back to your lists and the drawer."
    : prompts || runs
      ? `Archive takes it out of your lists and the drawer; ${readers} still read it, and you can bring it back from Archived.`
      : "Archive takes it out of your lists and the drawer, and can be undone.";
  const kept = runs === 1
    ? " The run keeps its own copy and still opens its group."
    : runs ? " The runs keep their own copy and still open their group." : "";
  return {
    text: `${keep} Delete removes it for good.${kept}`,
    loses: prompts ? lostBy(prompts) : null,
  };
}

/** "Used in 2 saved prompts — they will lose this set." (a Delete's cost, said first). */
export function lostBy(prompts: number): string {
  return `Used in ${plural(prompts, "saved prompt", "saved prompts")} — ${prompts === 1 ? "it" : "they"} will lose this set.`;
}

/** What "Recreate" says before it asks the AI again. */
export function recreateText(items: number): string {
  const these = items === 1 ? "this one item" : `these ${items} items`;
  return `The AI writes this list again. Its new items replace ${these}, and nothing runs with them until you say they look right. Undo recreate brings ${items === 1 ? "it" : "them"} back.`;
}

/** The one step a recreate kept: "Before the last recreate: 3 items, asked for “night animals”." */
export function beforeLine(before: { items: readonly string[]; request: string | null }): string {
  const asked = before.request ? `, asked for “${before.request}”` : "";
  return `Before the last recreate: ${plural(before.items.length, "item", "items")}${asked}. Undo recreate puts them back and drops the new ones.`;
}
