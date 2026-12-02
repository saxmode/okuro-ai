/**
 * Parked models — the client for GET /api/models/parked and
 * POST /api/models/parked/bring-back (okuro/orchestrator/api/models_api.py,
 * shapes from okuro.ai_models.parked.overview). A bring-back is a durable
 * `bring_back` job: its state is read through GET /api/jobs/{id}
 * (lib/jobs-api.ts), never through this module.
 */
import { api } from "@/lib/api";
import type { JobHandle } from "@/lib/jobs-api";

/** Who needed a parked model, and when (okuro models parked need). */
export interface ParkedNeed {
  first_at: string;
  last_at: string;
  count: number;
  by: string;
  line: string;
}

export interface ParkedRow {
  name: string;
  /** the name in plain words: no weight-file ending, `org/name` for a hub cache */
  display_name: string;
  /** the unit's path in its hot store — the key every call takes */
  rel: string;
  bytes: number;
  files: number;
  parked_at: string;
  state: "parked" | "restored" | string;
  restored_at: string;
  note: string;
  /** the hot store it comes back to */
  store: string;
  archive_store: string | null;
  need: ParkedNeed | null;
  /** parked rows only: free space on its hot store against its size */
  hot_free_bytes?: number | null;
  fits?: boolean;
  /** why it cannot come back now (short of space), in plain words */
  short?: string | null;
  /** it fits, but leaves less than the safety margin */
  warn?: string | null;
  /** its unsettled bring-back job, so a reloaded page keeps following it */
  job: { id: string; status: string } | null;
}

export interface ParkedOverview {
  configured: boolean;
  reason?: string;
  rows: ParkedRow[];
  stores: { name: string; path: string; free_bytes: number | null; total_bytes: number | null }[];
  hot_free_bytes: number | null;
  headroom_warn_gb: number | null;
  headroom_bytes: number | null;
  counts?: { parked: number; needed: number; parked_bytes: number };
}

export const parkedApi = {
  /** `all` also lists units already brought back (the page keeps the ones it
   *  brought back itself, so a finished row can say "done"). */
  list: (all = false) => api<ParkedOverview>(`/api/models/parked${all ? "?all=true" : ""}`),
  bringBack: (rel: string) =>
    api<JobHandle>("/api/models/parked/bring-back", {
      method: "POST",
      body: JSON.stringify({ rel }),
    }),
};

/** Binary gigabytes, one decimal — the unit the ledger and the CLI speak. */
export function gib(bytes: number | null | undefined): string {
  return bytes == null ? "?" : `${(bytes / 2 ** 30).toFixed(1)} GiB`;
}

/** A store's name as the owner says it ("nvme" → "NVMe"). */
export function storeLabel(name: string): string {
  return /^nvme$/i.test(name) ? "NVMe" : name;
}
