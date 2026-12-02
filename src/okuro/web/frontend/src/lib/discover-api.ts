/**
 * Library discover — the client for /api/library/discover/* and
 * /api/library/watches (src/okuro/web/app.py, backed by okuro.library.discover):
 * open-licence books, papers and standards that match what a project works on.
 *
 * The page reads the estimate before every action that can spend: a run can
 * make cloud calls (when the intents are not cached), a rebuild always does.
 */
import { api, ApiError } from "@/lib/api";
import { humanizeCron } from "@/lib/format";
import type { FileRow } from "@/lib/files-api";
import type { JobHandle } from "@/lib/jobs-api";

export type DiscoverKind = "book" | "textbook" | "paper" | "standard";
export type CandidateStatus = "new" | "ingested" | "dismissed" | "failed";
export type WatchMode = "suggest" | "auto";
export type Cadence = "daily" | "weekly" | "monthly";

export const CANDIDATE_STATUSES: readonly CandidateStatus[] = ["new", "ingested", "dismissed", "failed"];

/** What the candidates list can be filtered by; "all" asks the backend for every status. */
export type CandidateFilter = CandidateStatus | "all";

/**
 * Quality tier from OpenAlex (backend okuro.library.discover.quality):
 * reviewed venue or reviewing listing · repository-only preprint · not
 * resolvable · retracted (stored, never listed unless asked by name).
 */
export type QualityTier = "reviewed" | "preprint" | "unknown" | "retracted";

/**
 * The tier filter of the candidates list. "gate" sends no `tier`: the
 * backend applies its quality gate (convention library.quality.min_tier,
 * default reviewed). "all" = every tier but retracted.
 */
export type TierFilter = "gate" | "preprint" | "unknown" | "all";

/** An intent's channel: work = a gap-map need asked for it; interest = profile, roles, thoughts, followed sources. */
export type IntentChannel = "work" | "interest";
export const INTENT_CHANNELS: readonly IntentChannel[] = ["work", "interest"];

export interface DiscoverSource {
  name: string;
  enabled: boolean;
  kinds: DiscoverKind[];
  /** what the source holds, or why it is off */
  note: string;
}

export interface IntentVocab {
  thema?: string[];
  arxiv?: string[];
  openstax_subjects?: string[];
}

export interface Intent {
  id: string;
  project: string;
  topic: string;
  keywords: string[];
  must_terms: string[];
  exclude_terms: string[];
  vocab: IntentVocab;
  kinds: string[];
  recency_years: number | null;
  languages: string[];
  /** where the topic came from — see `originLabel` */
  origin: string[];
  rationale: string;
  enabled: boolean;
  /** written by a cloud call (false = derived without one) */
  llm: boolean;
  /** the owner changed keywords or terms by hand */
  edited?: boolean;
  /** derived from origin by the backend; absent on an older backend */
  channel?: IntentChannel;
  source_hash?: string;
  created_at: string;
  updated_at?: string;
}

export interface IntentPatch {
  keywords?: string[];
  must_terms?: string[];
  exclude_terms?: string[];
  enabled?: boolean;
}

export interface DiscoverEstimate {
  llm_calls: number;
  intents_cached: boolean;
  /** intents a run would use (count, when cached) */
  intents?: number;
  /** no gap map yet — the run builds one first; its call is in llm_calls */
  gap_map_needed: boolean;
  sources: string[];
  /** requests per source */
  http_calls: Record<string, number>;
  http_calls_total: number;
  approx_seconds: number;
  downloads: number;
  /** what a Rebuild costs: 1, or 2 when it must build a gap map first. Absent on an older backend. */
  rebuild_llm_calls?: number;
  /** OpenAlex quality lookups (DOI batches + title searches) — in http_calls_total, not per source */
  enrich_http_calls?: number;
  /** the OpenAlex part in credits (1000 a day without a key) */
  openalex?: {
    search_calls: number;
    enrich_batches: number;
    title_lookups_max: number;
    credits: number;
    daily_credits_keyless: number;
  };
  channels?: IntentChannel[];
}

/** What OpenAlex says about a candidate (null fields = unknown). */
export interface CandidateQuality {
  openalex_id?: string | null;
  type?: string | null;
  venue?: string | null;
  venue_type?: string | null;
  cited_by_count?: number | null;
  citations_per_year?: number | null;
  is_retracted?: boolean;
  published_version_doi?: string | null;
  oa_pdf_url?: string | null;
  year?: number | null;
  /** doi | arxiv | title | openalex (found by the OpenAlex search); null = not resolved */
  resolved_by?: string | null;
  /** title similarity of the match, 0..1 */
  confidence?: number | null;
  reason?: string | null;
  tier?: QualityTier;
  tier_reason?: string | null;
  fetched_at?: string;
}

export interface CandidateWhy {
  intent_id: string;
  /** the intent's topic */
  intent: string;
  origin: string[];
  relevance_method: "embed" | "keyword";
  relevance: number;
  novelty: number;
  authority: number;
  weights?: Partial<Record<"relevance" | "novelty" | "authority", number>>;
  /** an ingested file that already says this */
  covered_by?: { title: string; file_id: string; match: number } | null;
  /** the quality fields that fed authority */
  quality?: CandidateQuality;
}

/** Why a source would not hand the file to okuro (backend RefusedDownload.reason). */
export type RefusalReason = "http_403" | "web_page" | "no_file";

/**
 * A refused download the owner can fetch in a browser and attach: on the 502
 * of /ingest (beside `detail`) and on a failed candidate (`attach_hint`).
 */
export interface AttachHint {
  /** the page to open — the candidate's landing page when it has one */
  url: string;
  /** the address okuro was refused */
  download_url: string | null;
  reason: RefusalReason;
}

/** How an ingested candidate got into the library. */
export interface CandidateIngest {
  how: "fetch" | "attach";
  sha256: string | null;
  filename: string;
  bytes: number;
  at: string;
}

export interface Candidate {
  /** DB row id (12 hex) — the id for ingest and dismiss */
  id: string;
  /** "source:source_id", informational, may contain "/" */
  key: string;
  project: string;
  intent_id: string;
  source: string;
  source_id: string;
  title: string;
  authors: string[];
  year: number | null;
  url: string;
  pdf_url: string;
  licence: string;
  doi: string;
  isbn: string;
  kind: string;
  language: string;
  byte_size: number | null;
  abstract: string;
  subjects: string[];
  extra: Record<string, unknown>;
  score: number;
  scores: { relevance: number; novelty: number; authority: number };
  why: CandidateWhy;
  status: CandidateStatus;
  error: string | null;
  file_id: string | null;
  briefed_at: string | null;
  seen_at: string;
  updated_at: string;
  /** only on /run results: true the first time a search returns it */
  first_seen?: boolean;
  /** failed only: the source refused okuro — download by hand and attach. Absent on an older backend. */
  attach_hint?: AttachHint | null;
  /** ingested only: fetch or attach, with the stored file's sha256 */
  ingest?: CandidateIngest | null;
  /** quality tier; absent on an older backend */
  tier?: QualityTier;
  tier_reason?: string | null;
  quality?: CandidateQuality | null;
}

export type TierCounts = Record<QualityTier, number>;

export interface CandidatesResponse {
  candidates: Candidate[];
  /** every tier, for the status filter — absent on an older backend */
  tier_counts?: TierCounts;
  min_tier?: QualityTier;
  tiers?: QualityTier[];
}

export interface DiscoverRunRequest {
  project: string;
  sources?: string[];
  limit_per_intent?: number;
  /** omit for both channels */
  channels?: IntentChannel[];
}

export interface DiscoverRunResponse {
  project: string;
  intents: Intent[];
  intents_from: "cache" | "llm" | "fallback" | "none";
  intents_error: string | null;
  /** the rows that pass the quality gate (default: reviewed) */
  candidates: Candidate[];
  /** every row by tier (retracted is never listed) — absent on an older backend */
  groups?: Partial<Record<Exclude<QualityTier, "retracted">, Candidate[]>>;
  tier_counts?: TierCounts;
  min_tier?: QualityTier;
  /** OpenAlex enrichment of this run */
  quality?: { http_calls: number; credits: number; budget_remaining: number | null; errors: string[] };
  new_count: number;
  dropped: { unlicensed: number; duplicates: number; language: number; same_work?: number };
  llm_calls: number;
  estimate: DiscoverEstimate;
  /** source name → what went wrong; the other sources still ran */
  errors: Record<string, string>;
}

export interface WatchSummary {
  status: string;
  found: number;
  new: number;
  briefed: boolean;
  ingested: number;
  failed: number;
  artifact_id: string | null;
  signal_id: string | null;
  candidate_ids: string[];
}

export interface Watch {
  id: string;
  project: string;
  cron: string;
  mode: WatchMode;
  /** null = every enabled source */
  sources: string[] | null;
  max_items: number;
  max_mb: number;
  created_at: string;
  last_run_at: string | null;
  last_summary: WatchSummary | null;
  enabled: boolean;
}

export interface WatchCreate {
  project: string;
  cron: string;
  mode: WatchMode;
  sources?: string[];
  max_items?: number;
  max_mb?: number;
}

/** Rebuild cost when the estimate does not carry `rebuild_llm_calls` (older backend). */
export const REBUILD_LLM_CALLS = 1;

/** Every cadence runs at 06:00, weekly on Monday, monthly on the 1st. */
export const CADENCE_CRON: Record<Cadence, string> = {
  daily: "0 6 * * *",
  weekly: "0 6 * * 1",
  monthly: "0 6 1 * *",
};

function query(params: Record<string, string | number | undefined>): string {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== "") q.append(k, String(v));
  }
  const s = q.toString();
  return s ? `?${s}` : "";
}

const post = (body: unknown): RequestInit => ({ method: "POST", body: JSON.stringify(body) });
const enc = encodeURIComponent;

export const discoverApi = {
  sources: () => api<{ sources: DiscoverSource[] }>("/api/library/discover/sources"),

  intents: (project: string) =>
    api<{ intents: Intent[] }>(`/api/library/discover/intents${query({ project })}`),

  patchIntent: (id: string, patch: IntentPatch) =>
    api<{ intent: Intent }>(`/api/library/discover/intents/${enc(id)}`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    }),

  rebuild: (project: string) =>
    api<{ intents: Intent[]; llm_calls: number }>(
      "/api/library/discover/intents/rebuild",
      post({ project }),
    ),

  estimate: (project: string, channels?: readonly IntentChannel[]) =>
    api<DiscoverEstimate>(
      `/api/library/discover/estimate${query({ project, channels: channels?.length ? channels.join(",") : undefined })}`,
    ),

  run: (req: DiscoverRunRequest) =>
    api<DiscoverRunResponse | JobHandle>("/api/library/discover/run", post(req)),

  /** tier "gate" (or omitted) leaves the filter to the backend's quality gate. */
  candidates: (project: string, status: CandidateFilter, tier?: TierFilter) =>
    api<CandidatesResponse>(
      `/api/library/discover/candidates${query({ project, status, tier: tier && tier !== "gate" ? tier : undefined })}`,
    ),

  /** Downloads and ingests the candidate — slow, the row shows a spinner. */
  ingest: (id: string, project: string, claims?: boolean) =>
    api<{ file: FileRow } | JobHandle>(
      `/api/library/discover/candidates/${enc(id)}/ingest`,
      post(claims === undefined ? { project } : { project, claims }),
    ),

  /**
   * The file the owner downloaded for a refused candidate (multipart). Same
   * answer as ingest; `file.existed` when the candidate already had a file or
   * the bytes were already in the library.
   */
  attach: (id: string, project: string, file: File) => {
    const form = new FormData();
    form.append("file", file);
    form.append("project", project);
    return api<{ file: FileRow & { existed?: boolean }; candidate: Candidate } | JobHandle>(
      `/api/library/discover/candidates/${enc(id)}/attach`,
      { method: "POST", body: form },
    );
  },

  dismiss: (id: string) =>
    api<{ candidate: Candidate }>(`/api/library/discover/candidates/${enc(id)}/dismiss`, {
      method: "POST",
    }),

  watches: (project: string) => api<{ watches: Watch[] }>(`/api/library/watches${query({ project })}`),

  addWatch: (body: WatchCreate) => api<{ watch: Watch }>("/api/library/watches", post(body)),

  removeWatch: (id: string) => api<unknown>(`/api/library/watches/${enc(id)}`, { method: "DELETE" }),

  runWatch: (id: string) =>
    api<{ summary: WatchSummary }>(`/api/library/watches/${enc(id)}/run`, { method: "POST" }),
};

// ── Display helpers ──────────────────────────────────────────────────

const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

/** "1 cloud call" / "0 cloud calls". */
export function cloudCalls(n: number): string {
  return plural(n, "cloud call", "cloud calls");
}

/**
 * "3 sources · 14 requests · 0 cloud calls · ~20s". The requests are summed
 * from the per-source counts, so a picked subset is counted exactly. The time
 * is the backend's figure for all its sources.
 */
export function estimateLine(est: DiscoverEstimate | null | undefined, picked?: readonly string[]): string {
  if (!est) return "";
  const subset = picked ? est.sources.filter((s) => picked.includes(s)) : est.sources;
  // the quality lookup is not per source: it rides along with any subset
  const requests = picked
    ? subset.reduce((n, s) => n + (est.http_calls[s] ?? 0), 0) + (est.enrich_http_calls ?? 0)
    : est.http_calls_total;
  return [
    plural(subset.length, "source", "sources"),
    plural(requests, "request", "requests"),
    cloudCalls(est.llm_calls),
    `~${Math.max(1, Math.round(est.approx_seconds))}s`,
  ].join(" · ");
}

export function rebuildCost(est: DiscoverEstimate | null | undefined): number {
  return est?.rebuild_llm_calls ?? REBUILD_LLM_CALLS;
}

/**
 * One origin tag in words. Tags are `need:<id>`, `profile`, `role:<role_id>`
 * (backend contract). The intents payload carries no need text, so a need is
 * named by its id;
 * an unknown tag is shown as `from <tag>` rather than hidden.
 */
export function originLabel(tag: string): string {
  const [head, ...rest] = tag.split(":");
  const tail = rest.join(":").trim();
  if (head === "need") return tail ? `from need ${tail}` : "from a need";
  if (head === "profile") return "from your profile";
  if (head === "role") return tail ? `from role ${tail}` : "from a role";
  if (head === "thought") return tail ? `from thought ${tail}` : "from your thoughts";
  if (head === "followed") return "from followed sources";
  return `from ${tag}`;
}

const CHANNEL_LABEL: Record<IntentChannel, string> = { work: "Work", interest: "Interest" };

/** The intent's channel; an older backend sends none — derived from origin like the backend does. */
export function channelOf(i: Pick<Intent, "channel" | "origin">): IntentChannel {
  return i.channel ?? (i.origin.some((o) => o.startsWith("need:")) ? "work" : "interest");
}

export function channelLabel(c: IntentChannel): string {
  return CHANNEL_LABEL[c];
}

const TIER_LABEL: Record<QualityTier, string> = {
  reviewed: "Reviewed",
  preprint: "Preprint",
  unknown: "Unknown",
  retracted: "Retracted",
};

export function tierLabel(t: QualityTier): string {
  return TIER_LABEL[t] ?? t;
}

/** The candidate's tier; an older backend sends none → unknown. */
export function tierOf(c: Pick<Candidate, "tier" | "quality">): QualityTier {
  return c.tier ?? c.quality?.tier ?? "unknown";
}

export type TierTone = "success" | "warning" | "neutral" | "error";

const TIER_TONE: Record<QualityTier, TierTone> = {
  reviewed: "success",
  preprint: "warning",
  unknown: "neutral",
  retracted: "error",
};

export function tierTone(t: QualityTier): TierTone {
  return TIER_TONE[t] ?? "neutral";
}

/**
 * "Systems · 63 citations · 2020" — venue, citations and year, each part
 * only when known. Empty when OpenAlex knows nothing about the work.
 */
export function qualityLine(c: Pick<Candidate, "quality" | "year">): string {
  const q = c.quality;
  if (!q || (!q.venue && typeof q.cited_by_count !== "number")) return "";
  const parts: string[] = [];
  if (q.venue) parts.push(q.venue);
  if (typeof q.cited_by_count === "number") parts.push(plural(q.cited_by_count, "citation", "citations"));
  const year = q.year ?? c.year;
  if (year) parts.push(String(year));
  return parts.join(" · ");
}

/** "a, b ,, a , c" → ["a", "b", "c"]: trimmed, no blanks, first spelling kept. */
export function parseTerms(text: string): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const raw of text.split(",")) {
    const t = raw.trim();
    const key = t.toLowerCase();
    if (t && !seen.has(key)) {
      seen.add(key);
      out.push(t);
    }
  }
  return out;
}

export function termsText(terms: readonly string[]): string {
  return terms.join(", ");
}

/** "Every Monday at 06:00" — the cron in words, raw when unrecognised. */
export function cadenceLabel(cron: string): string {
  return humanizeCron(cron);
}

/** The cadence a cron was made from, or null when it is a custom one. */
export function cadenceOf(cron: string): Cadence | null {
  const hit = (Object.keys(CADENCE_CRON) as Cadence[]).find((c) => CADENCE_CRON[c] === cron.trim());
  return hit ?? null;
}

/** "J. Doe, A. Roe +2" — at most two names. */
export function authorsLine(authors: readonly string[]): string {
  if (authors.length === 0) return "—";
  const head = authors.slice(0, 2).join(", ");
  return authors.length > 2 ? `${head} +${authors.length - 2}` : head;
}

/** A licence with a non-commercial or no-derivatives clause carries a condition. */
export function licenceHasConditions(licence: string): boolean {
  return /\b(NC|ND)\b/i.test(licence.replace(/-/g, " "));
}

export interface RunStrip {
  found: number;
  fresh: number;
  inLibrary: number;
  unlicensed: number;
  /** dropped for being in another language */
  language: number;
}

/**
 * The result strip. `found` counts everything the sources returned, dropped
 * rows included; "already in library" is a candidate already ingested plus a
 * duplicate the backend dropped before scoring.
 */
export function runStrip(res: Pick<DiscoverRunResponse, "candidates" | "dropped" | "new_count">): RunStrip {
  const ingested = res.candidates.filter((c) => c.status === "ingested").length;
  const { unlicensed, duplicates, language } = res.dropped;
  return {
    found: res.candidates.length + unlicensed + duplicates + (language ?? 0),
    fresh: res.new_count,
    inLibrary: ingested + duplicates,
    unlicensed,
    language: language ?? 0,
  };
}

/** ["doab: timed out", "arxiv: 503"] — one muted line per source, not a toast per source. */
export function sourceErrorLines(errors: Record<string, string> | null | undefined): string[] {
  return Object.entries(errors ?? {}).map(([source, msg]) => `${source}: ${msg}`);
}

const INTENTS_FROM: Record<DiscoverRunResponse["intents_from"], string> = {
  cache: "cached",
  llm: "fresh",
  fallback: "fallback (no LLM)",
  none: "none",
};

/** "intents: cached" — where this run's search topics came from. */
export function intentsFromLine(from: DiscoverRunResponse["intents_from"]): string {
  return `intents: ${INTENTS_FROM[from] ?? from}`;
}

/** The first http(s) URL in a text — a 502 ingest error carries the one to download by hand. */
export function firstUrl(text: string | null | undefined): string | null {
  const m = /https?:\/\/[^\s"'<>)]+/.exec(text ?? "");
  return m ? m[0].replace(/[.,;:]+$/, "") : null;
}

/** 502: the source refused the download or answered with a landing page. */
export function isSourceRefusal(e: unknown): boolean {
  return e instanceof ApiError && e.status === 502;
}

/** The attach hint a refused /ingest carried beside its `detail`, or null. */
export function attachHintOf(e: unknown): AttachHint | null {
  if (!(e instanceof ApiError) || e.status !== 502) return null;
  const d = e.details as { attach_hint?: AttachHint | null } | undefined;
  return d && typeof d === "object" && d.attach_hint?.url ? d.attach_hint : null;
}

const REFUSAL_TEXT: Record<RefusalReason, string> = {
  http_403: "The source refused the download from okuro.",
  web_page: "The source gave okuro a web page, not the file.",
  no_file: "The source lists no file okuro can download.",
};

/** One sentence for why the owner has to download it themselves. */
export function refusalText(reason: RefusalReason | string): string {
  return REFUSAL_TEXT[reason as RefusalReason] ?? "The source would not give okuro the file.";
}

/** "12 found · 4 new · 1 ingested · briefing sent" — a watch's last run. */
export function watchSummaryLine(s: WatchSummary | null | undefined): string {
  if (!s) return "not run yet";
  const parts = [`${s.found} found`, `${s.new} new`, `${s.ingested} ingested`];
  if (s.failed > 0) parts.push(`${s.failed} failed`);
  if (s.briefed) parts.push("briefing sent");
  if (s.status && s.status !== "ok") parts.unshift(s.status);
  return parts.join(" · ");
}

/** "5 items · 200 MB" */
export function capsLine(w: Pick<Watch, "max_items" | "max_mb">): string {
  return `${plural(w.max_items, "item", "items")} · ${w.max_mb} MB`;
}
