/**
 * Library consensus pass — the client for /api/library/consensus
 * (src/okuro/web/app.py, backed by okuro.library.consensus). For one topic:
 * what each ingested source says, where they agree, where they contradict,
 * each point cited by file and locator (page / slide / timestamp).
 */
import { api } from "@/lib/api";

export type ConsensusStatus = "ok" | "partial" | "failed";

/** A citation resolved to a file. `verified` = the locator was among the
 *  excerpts the LLM was shown for that file. */
export interface ConsensusCitation {
  file_id: string;
  locator: string | null;
  verified: boolean;
}

export interface ConsensusPosition extends ConsensusCitation {
  claim: string;
}

export interface ConsensusAgreement {
  subject: string | null;
  claim: string;
  sources: ConsensusCitation[];
}

export interface ConsensusSide extends ConsensusCitation {
  position: string;
}

export interface ConsensusContradiction {
  point: string;
  sides: ConsensusSide[];
}

export interface ConsensusResult {
  positions: ConsensusPosition[];
  agreements: ConsensusAgreement[];
  contradictions: ConsensusContradiction[];
  open: string[];
  dropped_citations: number;
  input_chars: number;
  excerpts_used: number;
}

/** A source the run consulted; `label` is the S<n> the LLM saw. */
export interface ConsensusFile {
  file_id: string;
  label: string;
  title: string;
  kind: string | null;
  artifact_id: string | null;
  best_similarity: number | null;
  locators: (string | null)[];
}

interface ConsensusRunBase {
  id: string;
  project: string | null;
  topic: string;
  created_at: string;
  artifact_id: string | null;
  llm_calls: number;
  status: ConsensusStatus;
  error: string | null;
  kg_written: number;
}

export interface ConsensusRun extends ConsensusRunBase {
  files: ConsensusFile[];
  result: Partial<ConsensusResult>;
}

export interface ConsensusRunSummary extends ConsensusRunBase {
  file_count: number;
  agreement_count: number;
  contradiction_count: number;
}

export interface ConsensusEstimate {
  files: number;
  excerpts: number;
  input_chars: number;
  approx_tokens: number;
  llm_calls: number;
}

function query(params: Record<string, string | undefined>): string {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v) q.set(k, v);
  const s = q.toString();
  return s ? `?${s}` : "";
}

export const consensusApi = {
  list: (project?: string) =>
    api<{ runs: ConsensusRunSummary[] }>(`/api/library/consensus${query({ project })}`),

  get: (id: string) =>
    api<{ run: ConsensusRun }>(`/api/library/consensus/${encodeURIComponent(id)}`),

  estimate: (topic: string, project?: string) =>
    api<ConsensusEstimate>(`/api/library/consensus/estimate${query({ topic, project })}`),

  run: (body: { topic: string; project?: string; write_kg?: boolean }) =>
    api<{ run: ConsensusRun }>("/api/library/consensus/run", {
      method: "POST",
      body: JSON.stringify({
        topic: body.topic,
        project: body.project || null,
        write_kg: body.write_kg ?? false,
      }),
    }),
};

const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

function approxTokens(n: number): string {
  if (n < 1000) return `~${n} tokens`;
  return `~${Math.round(n / 1000)}k tokens`;
}

/** "8 sources · 31 excerpts · 1 LLM call · ~6k tokens"; no match → plain sentence. */
export function formatConsensusEstimate(e: ConsensusEstimate): string {
  if (e.files === 0) return "No uploaded file matches this topic.";
  return [
    plural(e.files, "source", "sources"),
    plural(e.excerpts, "excerpt", "excerpts"),
    plural(e.llm_calls, "LLM call", "LLM calls"),
    approxTokens(e.approx_tokens),
  ].join(" · ");
}

/** "S2 · slide 4" — the label the report uses for a citation. */
export function citationLabel(c: ConsensusCitation, files: ConsensusFile[]): string {
  const f = files.find((x) => x.file_id === c.file_id);
  return `${f?.label ?? "?"} · ${c.locator ?? "text"}`;
}

/** A contradiction with N sides as two-column rows: side A against each
 *  other side from a different file. */
export function contradictionRows(
  k: ConsensusContradiction,
): { point: string; a: ConsensusSide; b: ConsensusSide }[] {
  const [a, ...rest] = k.sides;
  if (!a) return [];
  return rest.filter((b) => b.file_id !== a.file_id).map((b) => ({ point: k.point, a, b }));
}
