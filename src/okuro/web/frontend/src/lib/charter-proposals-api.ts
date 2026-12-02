/**
 * Charter proposals — the client for GET /api/charter-proposals and
 * POST /api/charter-proposals/decide (okuro.sense.charter_proposals).
 *
 * An agent's set_project_charter files the exact text; the charter goes live
 * only when the owner approves it on WORK · Projects. The decision carries the
 * sha the page showed, so an approval covers exactly the text he read.
 */
import { api } from "@/lib/api";

export interface PendingCharter {
  project: string;
  body_sha: string;
  /** the proposed charter, in full */
  body: string;
  /** the live charter it would replace ("" when the project has none) */
  current: string;
  /** unified-diff lines without the file header: " ", "-", "+" or "@@" first */
  diff: string[];
  /** the project has no charter yet */
  new_charter: boolean;
  requested_at: string;
  requested_by: string;
  request_line: string;
}

export interface PendingCharters {
  pending: PendingCharter[];
  count: number;
}

export const charterProposalsApi = {
  list: () => api<PendingCharters>("/api/charter-proposals"),
  decide: (project: string, body_sha: string, approve: boolean) =>
    api<{ project: string; body_sha: string; state: string }>("/api/charter-proposals/decide", {
      method: "POST",
      body: JSON.stringify({ project, body_sha, approve }),
    }),
};
