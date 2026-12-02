// SPDX-License-Identifier: Apache-2.0
/**
 * THE 5-HOUR BUDGET the calm header draws as a ring around okuro's mark
 * (option A, owner pick 2026-11-04): grey until 80 %, the warning colour from
 * 80 %. Read from the quota API the panel already uses (`quotaApi.now()`).
 *
 * WHICH WINDOW is decided by its LENGTH (`window_s` = 5 h), never by its id:
 * claude calls it `session`, codex `primary`, and a provider whose windows
 * are not time-boxed (google) has no 5-hour budget at all — no ring then.
 */
import type { QuotaNow } from "@/lib/quota-api";

const FIVE_HOURS_S = 5 * 60 * 60;

/** From here the ring takes the warning colour (option A, rule 4). */
export const BUDGET_WARN_PCT = 80;

export interface Budget {
  /** 0–100, as the provider reports it. */
  pct: number;
  /** The provider's own name for the window ("5-hour session"). */
  label: string;
  /** epoch seconds, or null when the provider does not say. */
  resetsAt: number | null;
  tone: "quiet" | "warning";
}

export function budgetTone(pct: number): Budget["tone"] {
  return pct >= BUDGET_WARN_PCT ? "warning" : "quiet";
}

/** The 5-hour window of `provider`'s reading, or null (local, no reading,
 *  a reading that failed, or no window of that length). */
export function fiveHourBudget(now: QuotaNow | undefined, provider: string | null | undefined): Budget | null {
  if (!now || !provider) return null;
  const reading = now.providers.find((p) => p.provider === provider);
  if (!reading || reading.state !== "ok") return null;
  const w = reading.windows.find((x) => x.window_s === FIVE_HOURS_S);
  if (!w) return null;
  // A window whose reset has passed is shown as 0 % — the provider has not
  // been re-read since, but the budget it counted is gone.
  const pct = w.reset_passed ? 0 : Math.max(0, Math.min(100, w.used_pct));
  return { pct, label: w.label, resetsAt: w.reset_passed ? null : w.resets_at, tone: budgetTone(pct) };
}

/** "5-hour session · 56 % used · resets 14:30" — the exact numbers. */
export function budgetText(b: Budget, at: (epochS: number) => string = clock): string {
  const parts = [b.label, `${Math.round(b.pct)} % used`];
  if (b.resetsAt) parts.push(`resets ${at(b.resetsAt)}`);
  return parts.join(" · ");
}

function clock(epochS: number): string {
  return new Date(epochS * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}
