import { api } from "@/lib/api";

/**
 * About · Tiers, client side.
 *
 * Mirrors `GET /api/about/tiers` (src/okuro/web/app.py::api_about_tiers →
 * okuro.ai_models.tiers.overview). Every cell is computed server side by the
 * gate that decides it — the edition catalogue, the TTS engine registry, the
 * key catalogue and model_for (dictation, embeddings). This module holds no
 * tier fact of its own: no threshold, no edition name, no engine.
 */

export type CellState = "on" | "limited" | "off" | "varies";

export interface TierCell {
  state: CellState;
  note: string;
  values?: string[];
  from_gb?: number[];
  engines?: string[];
  count?: number;
}

export interface CapabilityRow {
  id: string;
  label: string;
  /** `edition` follows the tier; `per_repo` is chosen per repo (repo depth). */
  axis: "edition" | "per_repo";
  /** The function that decides this row. */
  source: string;
  /** model_for rows: the capability's levels, ascending. */
  ladder?: string[];
  cells: Record<string, TierCell>;
  error?: string;
}

export interface EditionRow {
  id: string;
  label: string;
  summary: string;
  hardware: string;
  min_vram_gb_exclusive: number | null;
  max_vram_gb: number | null;
  ceiling_gb: number | null;
  local_inference: boolean;
  current: boolean;
}

export interface DetectedGpu {
  index: number;
  name: string;
  vram_gb: number;
  is_display: boolean;
  servable: boolean;
  reserve_gb: number;
  usable_gb: number;
  /** The card whose usable VRAM decided the edition. */
  decides: boolean;
}

export interface CurrentTier {
  edition: string;
  label: string;
  source: "hardware" | "override";
  hardware_edition: string;
  override: string | null;
  override_env: string;
  usable_vram_gb: number;
  vram_ceiling_gb: number | null;
  local_inference: boolean;
  display_servable_min_gb: number;
  gpus: DetectedGpu[];
}

export interface AxisCurrent {
  value?: string;
  label?: string;
  reason?: string;
  entitled?: string;
  /** What the edition alone picks (model_for). */
  edition_pick?: string;
  error?: string;
}

export interface OverrideSwitch {
  env: string;
  moves: string;
  effect: string;
  value: string | null;
}

export interface TiersResponse {
  current: CurrentTier;
  editions: EditionRow[];
  capabilities: CapabilityRow[];
  axes_current: Record<string, AxisCurrent>;
  overrides: OverrideSwitch[];
  entitlement: { billing: boolean; note: string };
}

export function fetchTiers(): Promise<TiersResponse> {
  return api<TiersResponse>("/api/about/tiers");
}

/** Rows whose state differs between two editions — what a move changes. */
export function changedRows(
  rows: CapabilityRow[],
  from: string,
  to: string,
): CapabilityRow[] {
  return rows.filter((r) => {
    const a = r.cells[from];
    const b = r.cells[to];
    return a && b && (a.state !== b.state || a.note !== b.note);
  });
}
