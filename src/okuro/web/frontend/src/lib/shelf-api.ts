/**
 * Role shelves — the client for /api/roles/{id}/shelf and
 * /api/files/{id}/shelves (src/okuro/orchestrator/api/roles_shelf.py, backed by
 * okuro.roles.shelf). A shelf holds references to ingested files; roles_get
 * cites them when the role is adopted.
 */
import { api } from "@/lib/api";
import type { FileKind, FileStatus } from "@/lib/files-api";

export interface ShelfFile {
  id: string;
  title: string;
  filename: string;
  kind: FileKind;
  project: string | null;
  artifact_id: string | null;
  status: FileStatus;
  added_at: string;
  added_by: string | null;
  note: string | null;
  /** when claims were last learned from this file for this role; null = never */
  learned_at: string | null;
  /** live claim count right after the last learn run */
  claims_learned: number | null;
  unit_count: number;
  /** live KG triples citing the file's evidence artifact */
  claim_count: number;
}

export interface ShelfHit {
  file_id: string;
  title: string;
  kind: FileKind;
  locator: string | null;
  text: string;
  similarity: number | null;
}

export interface LearnEstimate {
  role_id: string;
  file_id: string;
  title: string;
  units: number;
  chars: number;
  /** what the claim extractor actually reads (its input is capped) */
  chars_read: number;
  truncated: boolean;
  approx_tokens: number;
  llm_calls: number;
}

export interface LearnResult {
  claims_extracted: number;
  /** measured: live claim count after minus before */
  claims_new: number;
  claim_count: number;
  learned_at: string;
}

export interface FileShelfRole {
  role_id: string;
  domain: string;
  added_at: string;
  note: string | null;
}

const role = (id: string) => `/api/roles/${encodeURIComponent(id)}/shelf`;

export const shelfApi = {
  list: (roleId: string) => api<{ role_id: string; files: ShelfFile[] }>(role(roleId)),

  add: (roleId: string, fileId: string, note?: string) =>
    api<{ added: boolean; title: string }>(role(roleId), {
      method: "POST",
      body: JSON.stringify({ file_id: fileId, note: note || null }),
    }),

  remove: (roleId: string, fileId: string) =>
    api<{ removed: boolean }>(`${role(roleId)}/${encodeURIComponent(fileId)}`, {
      method: "DELETE",
    }),

  search: (roleId: string, q: string, limit = 6) =>
    api<{ hits: ShelfHit[] }>(
      `${role(roleId)}/search?q=${encodeURIComponent(q)}&limit=${limit}`,
    ),

  estimate: (roleId: string, fileId: string) =>
    api<LearnEstimate>(`${role(roleId)}/${encodeURIComponent(fileId)}/learn`),

  learn: (roleId: string, fileId: string) =>
    api<LearnResult>(`${role(roleId)}/${encodeURIComponent(fileId)}/learn`, {
      method: "POST",
    }),

  forFile: (fileId: string) =>
    api<{ file_id: string; roles: FileShelfRole[] }>(
      `/api/files/${encodeURIComponent(fileId)}/shelves`,
    ),
};

/** "12 units · ~3k tokens · 1 LLM call" — what Learn costs, in one line. */
export function formatLearnEstimate(e: LearnEstimate): string {
  const tokens =
    e.approx_tokens >= 1000 ? `~${Math.round(e.approx_tokens / 1000)}k` : `~${e.approx_tokens}`;
  const parts = [
    `${e.units} ${e.units === 1 ? "unit" : "units"}`,
    `${tokens} tokens`,
    `${e.llm_calls} LLM ${e.llm_calls === 1 ? "call" : "calls"}`,
  ];
  if (e.truncated) {
    parts.push(`reads the first ${e.chars_read.toLocaleString()} of ${e.chars.toLocaleString()} characters`);
  }
  return parts.join(" · ");
}
