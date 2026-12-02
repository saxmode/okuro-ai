/**
 * Images and attachments in corpora — the client side of two backend features:
 *
 *   A · image captions   okuro.vision.describe — local VLM first, cloud only on
 *                        an explicit caption_images=true (memory c76b3cd0).
 *   B · attachments      wiki / folder attachments ingested as files, linked
 *                        per page in corpus_attachments (memory 01090b7c).
 *
 * Backend: POST /api/corpora/{id}/sync (QUERY params, not a body — memory
 * 54c45af8), GET /api/corpora/{id}/attachments, and the caption fields on
 * /api/files. Shared by pages/corpora.tsx and pages/files.tsx.
 */
import { api } from "@/lib/api";
import { formatBytes } from "@/lib/format";
import type { JobHandle } from "@/lib/jobs-api";

// ── Caption mode: the tri-state every surface carries ────────────────

/** off = caption_images=false · local = omitted (this machine's engine only)
 *  · cloud = caption_images=true (images may leave the machine). */
export type CaptionMode = "off" | "local" | "cloud";

export const CAPTION_MODES: readonly { value: CaptionMode; label: string }[] = [
  { value: "off", label: "Off" },
  { value: "local", label: "This machine only" },
  { value: "cloud", label: "Allow cloud" },
];

/** The wire value. `local` is OMITTED, never `null` or `false`: the backend
 *  reads an absent flag as "local engine only" and `false` as "off". */
export function captionParam(mode: CaptionMode): boolean | undefined {
  if (mode === "cloud") return true;
  if (mode === "off") return false;
  return undefined;
}

// ── Payload shapes ────────────────────────────────────────────────────

export type CaptionWhere = "local" | "cloud" | "none";
export type CaptionCost = "gpu_time" | "money" | null;

/** The caption dry run — sync estimate, folder estimate, or the `estimate`
 *  inside a sync's summary. */
export interface CaptionEstimate {
  images: number;
  cached: number;
  to_caption: number;
  within_cap: number;
  over_cap: number;
  cap: number;
  where: CaptionWhere;
  provider: string | null;
  model: string | null;
  cost: CaptionCost;
  cloud_allowed: boolean;
  leaves_machine: boolean;
  reason?: string;
}

/** What a sync (or an upload) did with images: last_change.captions. */
export interface CaptionSummary {
  enabled: boolean;
  cap: number;
  images: number;
  cached: number;
  captioned: number;
  failed: number;
  captions_deferred: number;
  where: CaptionWhere;
  provider: string | null;
  model: string | null;
  cost: CaptionCost;
  cloud_allowed: boolean;
  leaves_machine: boolean;
  cloud_calls?: number;
  reason?: string;
  /** images no engine could caption this run */
  unavailable?: number;
  errors?: string[];
  estimate?: CaptionEstimate;
}

export type AttachmentsDelta = "token" | "unavailable" | "truncated";

export interface AttachmentEstimate {
  attachments: number;
  by_kind: Record<string, number>;
  bytes: number;
  new: number;
  cached: number;
  version_bumps: number;
  /** failed files a sync reads once more: their reader changed since */
  retries?: number;
  retries_by_kind?: Record<string, number>;
  unchanged: number;
  media_deferred: number;
  unsupported: number;
  to_ingest: number;
  within_cap: number;
  over_cap: number;
  cap: number;
  ingest_media: boolean;
  claims: boolean;
  llm_calls: number;
  slow?: { audio_video: number; legacy_office: number };
  attachments_delta?: AttachmentsDelta;
}

/** What a sync did with attachments: last_change.attachments. */
export interface AttachmentSummary {
  ingested: number;
  versioned: number;
  unchanged: number;
  deferred: number;
  failed: number;
  removed: number;
  unsupported: number;
  enabled: boolean;
  ingest_media: boolean;
  cap: number;
  estimate?: AttachmentEstimate;
  errors?: string[];
  attachments_delta?: AttachmentsDelta;
}

export type AttachmentStatus = "ok" | "failed" | "deferred" | "unsupported" | "removed";

/** One row of GET /api/corpora/{id}/attachments: the link plus its file. */
export interface CorpusAttachment {
  corpus_id: string;
  item_key: string;
  attachment_id: string;
  /** the CURRENT version's file; null when nothing was ingested */
  file_id: string | null;
  version: string | null;
  filename: string;
  media_type: string | null;
  url: string | null;
  item_title: string | null;
  item_url: string | null;
  status: AttachmentStatus;
  error: string | null;
  file_title?: string | null;
  file_kind?: string | null;
  file_status?: string | null;
  unit_count?: number | null;
}

export interface DryRun {
  id: string;
  dry_run: true;
  caption_estimate?: CaptionEstimate;
  attachment_estimate?: AttachmentEstimate;
}

/** The three explicit controls a sync carries. */
export interface SyncControls {
  captions: CaptionMode;
  attachments: boolean;
  media: boolean;
}

export const DEFAULT_SYNC_CONTROLS: SyncControls = {
  captions: "local",
  attachments: true,
  media: false,
};

/** The query string for a sync or its dry run. Omitted values stay omitted. */
export function syncQuery(
  controls: SyncControls,
  extra: Record<string, boolean | undefined> = {},
): string {
  const q = new URLSearchParams();
  const params: Record<string, boolean | undefined> = {
    ...extra,
    caption_images: captionParam(controls.captions),
    ingest_attachments: controls.attachments ? undefined : false,
    ingest_media: controls.media ? true : undefined,
  };
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined) q.append(k, String(v));
  }
  const s = q.toString();
  return s ? `?${s}` : "";
}

/** POST /api/corpora/{id}/sync — the corpus and the corpus_sync job it started. */
export interface CorpusSyncAccepted extends JobHandle {
  id: string;
  status: string;
  message: string;
}

export const corpusMediaApi = {
  /** Dry run: counts and provider, nothing fetched beyond the listing. */
  estimate: (id: string, controls: SyncControls) =>
    api<DryRun>(
      `/api/corpora/${encodeURIComponent(id)}/sync${syncQuery(controls, {
        estimate_captions: true,
        estimate_attachments: true,
      })}`,
      { method: "POST" },
    ),
  /** Always a corpus_sync job (202): `{id, status, message, job_id, kind, label, reason}`. */
  sync: (id: string, controls: SyncControls, full = false) =>
    api<CorpusSyncAccepted>(
      `/api/corpora/${encodeURIComponent(id)}/sync${syncQuery(controls, { full: full || undefined })}`,
      { method: "POST" },
    ),
  attachments: (id: string, itemKey?: string) =>
    api<{ id: string; item_key: string | null; attachments: CorpusAttachment[] }>(
      `/api/corpora/${encodeURIComponent(id)}/attachments${
        itemKey !== undefined ? `?item_key=${encodeURIComponent(itemKey)}` : ""
      }`,
    ),
};

// ── Wording: one sentence per fact, shared by every surface ───────────

const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

/** "on this machine · local · qwen…" / "in the cloud · openai · gpt…". */
export function whereLabel(e: Pick<CaptionEstimate, "where" | "provider" | "model">): string {
  const head =
    e.where === "local" ? "on this machine" : e.where === "cloud" ? "in the cloud" : "no vision engine";
  return [head, e.where === "none" ? null : e.provider, e.model].filter(Boolean).join(" · ");
}

export function costLabel(cost: CaptionCost): string {
  if (cost === "gpu_time") return "GPU time on this machine";
  if (cost === "money") return "paid cloud calls";
  return "no cost";
}

/** Captions dry run as one line of counts. */
export function captionEstimateFacts(e: CaptionEstimate): string[] {
  const out = [
    `${e.to_caption} to caption`,
    `${e.cached} cached`,
    `cap ${e.cap}`,
  ];
  if (e.over_cap > 0) out.push(`${e.over_cap} over the cap — next sync`);
  return out;
}

/** A sync's caption result as one line of counts. */
export function captionResultFacts(s: CaptionSummary): string[] {
  const out = [`${s.captioned} captioned`, `${s.cached} cached`];
  if (s.failed > 0) out.push(`${s.failed} failed`);
  if (s.captions_deferred > 0) out.push(`${s.captions_deferred} deferred`);
  if ((s.unavailable ?? 0) > 0) out.push(`${s.unavailable} without an engine`);
  if ((s.cloud_calls ?? 0) > 0) out.push(plural(s.cloud_calls!, "cloud call", "cloud calls"));
  return out;
}

/** "3 document · 1 slides" — by_kind in a stable order. */
export function byKindLabel(byKind: Record<string, number>): string {
  return Object.entries(byKind)
    .filter(([, n]) => n > 0)
    .sort((a, b) => a[0].localeCompare(b[0]))
    .map(([k, n]) => `${n} ${k}`)
    .join(" · ");
}

export function attachmentEstimateFacts(e: AttachmentEstimate): string[] {
  const out = [`${e.to_ingest} to ingest`];
  const kinds = byKindLabel(e.by_kind);
  if (kinds) out.push(kinds);
  out.push(formatBytes(e.bytes));
  if (e.version_bumps > 0) out.push(plural(e.version_bumps, "new version", "new versions"));
  if ((e.retries ?? 0) > 0) out.push(plural(e.retries!, "failed file re-read", "failed files re-read"));
  if (e.unchanged > 0) out.push(`${e.unchanged} unchanged`);
  if (e.unsupported > 0) out.push(`${e.unsupported} unsupported`);
  if (e.media_deferred > 0) out.push(`${e.media_deferred} audio/video deferred`);
  if (e.over_cap > 0) out.push(`${e.over_cap} over the cap — next sync`);
  return out;
}

export function attachmentResultFacts(s: AttachmentSummary): string[] {
  const out = [`${s.ingested} ingested`];
  if (s.versioned > 0) out.push(plural(s.versioned, "new version", "new versions"));
  out.push(`${s.unchanged} unchanged`);
  if (s.removed > 0) out.push(`${s.removed} removed`);
  if (s.unsupported > 0) out.push(`${s.unsupported} unsupported`);
  if (s.deferred > 0) out.push(`${s.deferred} deferred`);
  if (s.failed > 0) out.push(`${s.failed} failed`);
  return out;
}

/** How attachment-only changes at the source are noticed, or null when the
 *  backend did not say (a local folder always sees them). */
export function deltaLabel(delta: AttachmentsDelta | undefined): string | null {
  if (delta === "token") return "attachment-only changes are detected";
  if (delta === "unavailable")
    return "attachment-only changes are not detected — use Full re-fetch to pick them up";
  if (delta === "truncated")
    return "the attachment listing was cut short — attachment-only changes need Full re-fetch";
  return null;
}
