// <!-- AGENT_HEADER
// role: code
// purpose: Why the items of a job could not be made, for its info bubble
//   (owner ask 2026-11-03: "could not be made" must say what exactly went
//   wrong). The reasons are okuro's own recorded text, never reworded; one
//   job's failures usually share a cause whose text differs only in its
//   measurements ("20.1 GB is free" vs "26.8 GB is free"), so a reason is
//   grouped by its words with every number read as one, and the group shows
//   its NEWEST text in full.
// index: Failed | ReasonGroup | groupReasons | itemList
// AGENT_HEADER_END -->

/** A failed item: its 1-based place in the job, and okuro's recorded reason. */
export interface Failed {
  n: number;
  error?: string | null;
}

/** One cause: the items it stopped, and its newest text in full. */
export interface ReasonGroup {
  text: string | null;
  items: number[];
}

/** said when okuro kept no reason for an item — never a guess */
export const NO_REASON = "okuro kept no reason for this one.";

const shape = (text: string) => text.replace(/\d+(?:[.,]\d+)?/g, "#").replace(/\s+/g, " ").trim();

/**
 * The failed items grouped by cause, the cause stopping most items first
 * (equal counts: the one seen first). An item without a reason is its own
 * group with `text` null.
 */
export function groupReasons(failed: readonly Failed[]): ReasonGroup[] {
  const groups = new Map<string, { text: string | null; items: number[]; last: number }>();
  for (const f of failed) {
    const text = f.error?.trim() || null;
    const key = text === null ? "\u0000none" : shape(text);
    const g = groups.get(key);
    if (!g) groups.set(key, { text, items: [f.n], last: f.n });
    else {
      g.items.push(f.n);
      if (f.n >= g.last) {
        g.last = f.n;
        g.text = text;
      }
    }
  }
  return [...groups.values()]
    .map(({ text, items }) => ({ text, items: [...items].sort((a, b) => a - b) }))
    .sort((a, b) => b.items.length - a.items.length);
}

/** "#2", "#2 and #5", "#2, #3, #4 and #5" */
export function itemList(items: readonly number[]): string {
  const said = items.map((n) => `#${n}`);
  return said.length < 2 ? said.join("") : `${said.slice(0, -1).join(", ")} and ${said.at(-1)}`;
}
