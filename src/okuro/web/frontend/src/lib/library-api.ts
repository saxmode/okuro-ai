/**
 * Library gap map — the client for /api/library/gaps (src/okuro/web/app.py,
 * backed by okuro.library.gaps): what a project asks about that no ingested
 * file covers.
 */
import { api } from "@/lib/api";

export type GapClass = "covered" | "thin" | "missing" | "unscored";
export type GapRunStatus = "ok" | "partial" | "failed";

/** Shown in this order: the gaps first, they are the point of the map. */
export const GAP_CLASSES: readonly GapClass[] = ["missing", "thin", "covered", "unscored"];

export interface GapEvidence {
  file_id: string;
  title: string | null;
  locator: string | null;
  /** null = a text-scan match, not a semantic one */
  similarity: number | null;
  project: string | null;
  /** the file is tagged to the mapped project (false = another project or none) */
  in_project: boolean;
  snippet: string;
}

export interface GapNeed {
  topic: string;
  question: string;
  why_it_matters: string;
}

export interface GapCoverage extends GapNeed {
  class: GapClass;
  best_similarity: number | null;
  /** distinct files at or above the relevance threshold */
  files: number;
  text_match_only: boolean;
  evidence: GapEvidence[];
  error?: string;
}

export type GapCounts = Record<GapClass, number>;

export interface GapSummary {
  counts?: GapCounts;
  sources?: Record<string, number>;
  needs_from?: "distilled" | "cache";
  sources_changed?: boolean;
  scored?: boolean;
  thresholds?: {
    covered_min_similarity: number;
    covered_min_files: number;
    thin_min_similarity: number;
  };
}

export interface GapRun {
  id: string;
  project: string;
  created_at: string;
  needs: GapNeed[];
  coverage: GapCoverage[];
  summary: GapSummary;
  artifact_id: string | null;
  llm_calls: number;
  status: GapRunStatus;
  error: string | null;
}

export interface GapEstimate {
  project: string;
  llm_calls: number;
  input_chars: number;
  approx_tokens: number;
  cached_needs: boolean;
  raw_items: number;
  sources: Record<string, number>;
}

export interface GapRunResponse {
  run: GapRun;
  artifact_id: string | null;
  estimate: GapEstimate;
}

const q = (project: string, extra: Record<string, string> = {}) =>
  new URLSearchParams({ project, ...extra }).toString();

export const libraryApi = {
  latest: (project: string) => api<{ run: GapRun | null }>(`/api/library/gaps?${q(project)}`),
  estimate: (project: string, refresh = false) =>
    api<GapEstimate>(`/api/library/gaps/estimate?${q(project, refresh ? { refresh: "true" } : {})}`),
  run: (project: string, refresh = false) =>
    api<GapRunResponse>("/api/library/gaps/run", {
      method: "POST",
      body: JSON.stringify({ project, refresh }),
    }),
};

/** The run's rows of one class, in the order the backend scored them. */
export function rowsOf(run: GapRun | null | undefined, cls: GapClass): GapCoverage[] {
  return (run?.coverage ?? []).filter((r) => r.class === cls);
}

/** Counts from the summary, falling back to counting the rows. */
export function countsOf(run: GapRun | null | undefined): GapCounts {
  const fromRows: GapCounts = { covered: 0, thin: 0, missing: 0, unscored: 0 };
  for (const r of run?.coverage ?? []) fromRows[r.class] += 1;
  return run?.summary?.counts ?? fromRows;
}

/** "1 LLM call · ~1,234 tokens" — or the reason a run costs nothing. */
export function estimateLine(est: GapEstimate | null | undefined): string {
  if (!est) return "";
  if (est.raw_items === 0) return "Nothing to read: no open todos, charter, progress, thoughts or handovers.";
  if (est.llm_calls === 0) return "Reuses the saved needs · no LLM call";
  const tokens = est.approx_tokens.toLocaleString("en-US");
  return `${est.llm_calls} LLM call${est.llm_calls === 1 ? "" : "s"} · ~${tokens} tokens`;
}

/** "slide 3 · 0.71" — similarity to two decimals, or "text match". */
export function evidenceLabel(e: GapEvidence): string {
  const sim = e.similarity === null ? "text match" : e.similarity.toFixed(2);
  return e.locator ? `${e.locator} · ${sim}` : sim;
}
