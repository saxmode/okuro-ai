/**
 * Pure logic behind the Briefing section of /know/sources (the daily email).
 * Kept out of the page so it can be tested without rendering it.
 */

export type BriefingSend = {
  id: string;
  sent_at: string;
  test: 0 | 1;
  kit: string | null;
  items: number;
  recipients: number;
  delivered: number;
  outcome: "sent" | "partial" | "failed" | "skipped";
  error: string | null;
};

/**
 * "a@x.ch, b@y.ch; c@z.ch" → three addresses. Commas, semicolons and
 * whitespace all separate; blanks and repeats (case-insensitive) drop out.
 */
export function parseAddresses(raw: string): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const part of raw.split(/[\s,;]+/)) {
    const a = part.trim();
    if (!a || seen.has(a.toLowerCase())) continue;
    seen.add(a.toLowerCase());
    out.push(a);
  }
  return out;
}

/** The newest send that was not a test — `sends` arrive newest first. */
export function lastRealSend(sends: BriefingSend[]): BriefingSend | null {
  return sends.find((s) => !s.test) ?? null;
}

/**
 * Only the keys whose draft differs from what is saved — a Save that sends
 * unchanged values would still rewrite them, and a no-op Save stays disabled.
 */
export function changedSettings(
  draft: Record<string, string>,
  saved: Record<string, string>,
): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [k, v] of Object.entries(draft)) {
    if (v.trim() !== (saved[k] ?? "")) out[k] = v.trim();
  }
  return out;
}
