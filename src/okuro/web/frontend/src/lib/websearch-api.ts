/**
 * Web search API client — the bundled SearXNG behind Settings › Keys.
 *
 * Backend: `src/okuro/orchestrator/api/websearch.py`. SearXNG is okuro's
 * keyless web-search fallback (used when no Brave / Tavily / Exa key is
 * set). It is installed only on an explicit user action; install runs as a
 * background job the page polls through `status()`.
 *
 * No keyring session is needed — nothing secret is read or returned.
 */

import { api } from "./api";

export type SearxngState = "running" | "stopped" | "not_installed";

export type SearxngJob = {
  state: "idle" | "running" | "done" | "failed";
  phase: string | null;
  error: string | null;
  started_at: number | null;
  finished_at: number | null;
};

export type SearxngStatus = {
  installed: boolean;
  running: boolean;
  state: SearxngState;
  service: { name: string; unit_installed: boolean; active: boolean; state: string };
  port: number;
  url: string;
  home: string;
  ref: string | null;
  pinned_ref: string;
  update_available: boolean;
  autostart: boolean;
  license: string;
  license_url: string;
  source_url: string;
  source_ref_url: string;
  footprint?: { disk_bytes: number; rss_bytes: number | null };
  job: SearxngJob;
};

export type SearxngTestResult = {
  ok: boolean;
  query: string;
  count: number;
  elapsed_ms: number | null;
  detail: string | null;
  message: string | null;
  results: { title: string; url: string; snippet: string; source: string; published?: string }[];
};

const base = "/api/websearch/searxng";

export const websearchApi = {
  status: () => api<SearxngStatus>(base),
  install: () => api<SearxngStatus>(`${base}/install`, { method: "POST" }),
  start: () => api<SearxngStatus>(`${base}/start`, { method: "POST" }),
  stop: () => api<SearxngStatus>(`${base}/stop`, { method: "POST" }),
  test: (query?: string) =>
    api<SearxngTestResult>(`${base}/test`, {
      method: "POST",
      body: JSON.stringify(query ? { query } : {}),
    }),
};
