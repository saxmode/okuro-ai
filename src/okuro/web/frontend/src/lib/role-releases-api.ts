/**
 * Role releases — the client for GET /api/role-releases and
 * POST /api/role-releases/decide (okuro/orchestrator/api/role_releases_api.py,
 * shapes from okuro.roles.release.pending).
 *
 * A role is private until the owner releases its exact text (owner rule
 * 2026-11-03). A decision is posted with the `body_sha` the page showed, so a
 * release can never cover text he did not read; a changed text answers 409.
 */
import { api } from "@/lib/api";

/** The text columns of a role — the part a release binds to. */
export interface RoleBody {
  domain: string;
  description: string;
  prompt: string;
  lean_prompt: string;
  micro_prompt: string;
  person_preset: string;
}

export interface RoleChange {
  column: keyof RoleBody;
  /** unified-diff lines without the file header: " ", "-", "+" or "@@" first */
  diff: string[];
}

export interface PendingRelease {
  role_id: string;
  body_sha: string;
  body: RoleBody;
  requested_at: string;
  requested_by: string;
  request_line: string;
  /** no earlier text of this role was ever released */
  new_role: boolean;
  /** what changed since the role's last released text */
  changes: RoleChange[];
  /** words from the owner's private token list that this text carries */
  private_words: string[];
}

export interface PendingList {
  pending: PendingRelease[];
  count: number;
}

export const roleReleasesApi = {
  list: () => api<PendingList>("/api/role-releases"),
  decide: (role_id: string, body_sha: string, release: boolean) =>
    api<{ role_id: string; body_sha: string; state: string }>("/api/role-releases/decide", {
      method: "POST",
      body: JSON.stringify({ role_id, body_sha, release }),
    }),
};

/** The columns in reading order, named as the owner says them. */
export const COLUMN_LABEL: Record<keyof RoleBody, string> = {
  description: "Description",
  domain: "Domain",
  prompt: "Full text",
  lean_prompt: "Lean text",
  micro_prompt: "Micro text",
  person_preset: "Person preset",
};

export const COLUMN_ORDER: (keyof RoleBody)[] = [
  "description",
  "domain",
  "prompt",
  "lean_prompt",
  "micro_prompt",
  "person_preset",
];
