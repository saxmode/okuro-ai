// SPDX-License-Identifier: Apache-2.0
/**
 * WORK › BRIDGE › budget — the client of `/api/quota/*`
 * (backend: `okuro/web/quota_page.py`, data: `okuro/bridge/quota`).
 */
import { api } from "@/lib/api";

export interface QuotaForecast {
  pct_per_hour: number;
  /** epoch seconds when the window reaches 100 % at the current pace */
  full_at: number;
  runs_out_first: boolean;
}

export interface QuotaWindow {
  window: string;
  label: string;
  used_pct: number;
  resets_at: number | null;
  window_s: number | null;
  /** Google: the model in this family that is used the most */
  worst_model?: string | null;
  /** observed before a reset that has since passed — shown as 0 % */
  reset_passed?: boolean;
  forecast: QuotaForecast | null;
}

export interface QuotaSpend {
  used: number | null;
  limit: number | null;
  currency: string;
  label: string;
}

/** `unavailable`: the CLI is installed, but its provider's terms do not let
 *  okuro read the plan usage — `error` then says "quota not available for …"
 *  and `windows` is empty. `expired` only survives in readings stored
 *  before 3.3.0. */
export type QuotaState = "ok" | "absent" | "expired" | "error" | "unavailable";

export interface QuotaReading {
  provider: string;
  label: string;
  plan: string | null;
  state: QuotaState;
  error: string | null;
  observed_at: number;
  source: string;
  windows: QuotaWindow[];
  spend: QuotaSpend | null;
}

export interface QuotaNow {
  at: number;
  providers: QuotaReading[];
}

export interface QuotaSeries {
  provider: string;
  window: string;
  /** [epoch seconds, used %], oldest first */
  points: [number, number][];
}

export interface QuotaHistory {
  since: number;
  series: QuotaSeries[];
}

export const quotaApi = {
  now: (refresh = false) => api<QuotaNow>(`/api/quota/now${refresh ? "?refresh=true" : ""}`),
  history: (hours = 168) => api<QuotaHistory>(`/api/quota/history?hours=${hours}`),
};
